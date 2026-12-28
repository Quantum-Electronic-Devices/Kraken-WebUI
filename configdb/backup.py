"""
Backup and restore of the configuration database (MongoDB): all documents of the collections ``SensorHost`` and
``Sensor``.

The backup is a tar archive compressed with gzip (``.tar.gz``) in the layout of a directory dump of ``mongodump``, so
that ``mongorestore`` restores it without the web interface (the database is ``sensor_config`` unless configured
otherwise)::

    README.txt                              what the backup is and the commands that restore it
    kraken-backup.json                      what the backup is, see below
    kraken-backup.sig                       the signature of the other files, see below
    sensor_config/SensorHost.bson           the documents as stored, one BSON document after the other
    sensor_config/SensorHost.metadata.json  the indexes of the collection
    sensor_config/Sensor.bson
    sensor_config/Sensor.metadata.json

    tar -xzf kraken-config-<time>.tar.gz -C dump
    mongorestore --drop --nsInclude='sensor_config.*' dump

``--drop`` replaces the two collections and their indexes; other collections are not touched. Into a database of
another name: ``--nsFrom='sensor_config.*' --nsTo='<name>.*'``.

``kraken-backup.json`` is ``{"format": "kraken-config-backup", "version": 2, "created": "2026-01-01T12:00:00Z",
"webui_version": "1.0.0", "database": "sensor_config", "schema_migration": "2026-01-01T120000Z_name"}``.
``schema_migration`` is the schema of the database: the name of the schema migration it is on (the entry
``{"is_current": true}`` of its collection ``migrations_log``), null for the initial schema. The same documents give
the same archive, but for ``created``.

The web interface signs its backups and restores only what it signed (:func:`sign`, :func:`verify`): an HMAC-SHA256
with the secret key of the installation (``SECRET_KEY``; the keys in ``SECRET_KEY_FALLBACKS`` are accepted as well, so
that backups stay valid after the key was changed). ``kraken-backup.sig`` is ``{"algorithm": "HMAC-SHA256",
"signature": "<hex>"}``, the signature of the names and contents of the other files (:func:`archive_message`), not
of the archive around them or the name of their directory. ``mongorestore`` does not look at it.

A backup is only made of a database whose documents are all valid (see below): a backup with an invalid document
could not be restored here. :meth:`ConfigBackup.export` raises :class:`InvalidDocuments` otherwise.

The web interface reads the archive without unpacking it to disk (:func:`read_archive`): only these files, below
one directory, and no links. An archive without a valid signature, like a dump made with ``mongodump`` or a backup of
another installation, is refused.

A restore replaces all documents: afterwards the two collections hold exactly the documents of the backup. It takes
two requests with the same file, see :class:`ConfigBackup`:

* :meth:`ConfigBackup.preview` checks the file and tells what a restore would change, without changing anything. A
  backup of another schema is refused. Every document is validated with the model of its collection, like in the
  editor, and against the unique indexes. With errors, the backup cannot be restored.
* :meth:`ConfigBackup.restore` takes the token of the preview, a hash of the file and of the documents in the
  database. If the database changed since, nothing is restored and the new preview is raised. Otherwise all changes are
  written in one transaction, which needs a replica set: whoever follows the database sees one consistent change.

The rows of the sensors in the sensor data database are not changed, see :mod:`configdb.data_backup` for their backup.
The preview names the sensors a restore removes whose rows stay enabled there (``"enabled_rows"``).
"""

import gzip
import hashlib
import io
import itertools
import json
import logging
import tarfile
import zlib
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import bson
import bson.errors
import pymongo.errors
from bson import json_util
from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from django.conf import settings
from django.utils.crypto import constant_time_compare, salted_hmac
from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from core.version import app_version

from .changes import remember_writer, restore_writer
from .datadb import DataDatabaseError, DataDatabaseNotConfigured, has_channels
from .errors import DuplicateKey, RepositoryError, database_error, json_safe_errors
from .repository import compute_revision, field_values, from_bson, in_scope, to_bson
from .schema import COLLECTIONS, CollectionSpec

FORMAT = "kraken-config-backup"
# A changed format gets a new version, and must stay backward compatible: the backups of this version must still be
# restorable.
VERSION = 2
# The file of the archive that says what the backup is
ABOUT = "kraken-backup.json"
# The file of the archive with the commands that restore it
README = "README.txt"
# The name of a backup file starts with it
FILE_PREFIX = "kraken-config"
FILE_SUFFIX = ".tar.gz"
# The file of the archive with the signature of the other files
SIGNATURE = "kraken-backup.sig"
ALGORITHM = "HMAC-SHA256"
# Keeps the signatures of backups apart from everything else signed with the secret key
SALT = "kraken.backup"
# The collection with the schema migrations applied to the database
MIGRATIONS_LOG = "migrations_log"
# How the collections are called in a preview, by their name
TITLES = {"SensorHost": "Sensor hosts", "Sensor": "Sensors"}

JSON_OPTIONS = json_util.CANONICAL_JSON_OPTIONS.with_options(uuid_representation=UuidRepresentation.STANDARD)

logger = logging.getLogger(__name__)

Documents = dict[str, dict[str, Any]]
Transaction = Callable[[Any, Callable[[Any], Any]], Any]
EnabledRows = Callable[[Collection[UUID]], set[UUID]]


class BackupFileError(Exception):
    """The file is no backup that can be restored to this database. The message says why."""


class InvalidDocuments(Exception):
    """
    The database has invalid documents, so no backup is made.

    Parameters
    ----------
    errors: list[dict]
        The documents and their errors: ``{"id", "label", "section", "messages"}``.
    """

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        count = len(errors)
        super().__init__(
            f"No backup was made: {count} document{'s' if count != 1 else ''} of the database "
            f"{'are' if count != 1 else 'is'} invalid, so the backup could not be restored. Correct or delete "
            f"{'them' if count != 1 else 'it'} first."
        )
        self.errors = errors


class FileTooLarge(Exception):
    """A compressed backup file is larger than allowed once it is decompressed."""


class StaleRestore(Exception):
    """
    The database is not, or no longer, as the preview a restore was confirmed with.

    Parameters
    ----------
    preview: dict
        The preview of the restore as it would be now.
    """

    def __init__(self, preview: dict[str, Any]) -> None:
        super().__init__("The database was changed since the preview. Check the changes again.")
        self.preview = preview


class DatabaseChanged(Exception):
    """The database changed between the preview and the transaction of a restore. Raised in the transaction."""


def timestamp(now: datetime | None = None) -> str:
    """Return a time, by default the current one, in UTC as ``2026-01-01T12:00:00Z``."""
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def filename(prefix: str, created: str, suffix: str) -> str:
    """Return the name of the file of a backup created at `created` (see :func:`timestamp`), e.g. with ``.tar.gz``."""
    return f"{prefix}-{created.replace('-', '').replace(':', '')}{suffix}"


GZIP_MAGIC = b"\x1f\x8b"
# The number of bytes decompressed at a time
CHUNK_SIZE = 64 * 1024


def dump(data: Mapping[str, Any]) -> bytes:
    """Return the text of a JSON file of a backup: indented, with the keys in their order, in UTF-8."""
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def compress(text: bytes) -> bytes:
    """Compress a backup file with gzip. The same content gives the same bytes: no time is stored."""
    return gzip.compress(text, mtime=0)


def decompress(body: bytes, limit: int | None) -> bytes:
    """
    Return the content of a backup file, which may be compressed with gzip.

    Parameters
    ----------
    body: bytes
        The file.
    limit: int or None
        The largest size of the content in bytes, None for any.

    Raises
    ------
    FileTooLarge
        If the content is larger than the limit. The file is decompressed in pieces and no further than that.
    BackupFileError
        If the compressed file is damaged or incomplete.
    """
    if not body.startswith(GZIP_MAGIC):
        return body
    decompressor = zlib.decompressobj(wbits=31)
    text = bytearray()
    data = body
    try:
        while data and not decompressor.eof:
            text += decompressor.decompress(data, CHUNK_SIZE)
            if limit is not None and len(text) > limit:
                raise FileTooLarge()
            data = decompressor.unconsumed_tail
    except zlib.error:
        raise BackupFileError("The file is no backup: it is damaged and cannot be decompressed.") from None
    if not decompressor.eof:
        raise BackupFileError("The file is no backup: it is incomplete and cannot be decompressed.")
    return bytes(text)


def header() -> dict[str, Any]:
    """Return the first keys of a backup file: its format, when it was created and by which version."""
    return {"format": FORMAT, "version": VERSION, "created": timestamp(), "webui_version": app_version()}


def parse_file(body: bytes) -> dict[str, Any]:
    """
    Parse the JSON file that says what a backup is and check it.

    Raises
    ------
    BackupFileError
        If the body is no JSON object, or no backup of this format and version.
    """
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise BackupFileError(f"The file cannot be read: {exc}.") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupFileError(f"The file is no backup of this kind (format {FORMAT}).")
    if data.get("version") != VERSION:
        raise BackupFileError(
            f"The backup has version {data.get('version')!r} of the format, this web interface reads version {VERSION}."
        )
    return data


def readme(about: Mapping[str, Any], names: Collection[str]) -> bytes:
    """
    Return the text of :data:`README`: what the archive is and how ``mongorestore`` restores it.

    Parameters
    ----------
    about: Mapping
        The content of :data:`ABOUT`.
    names: Collection[str]
        The names of the collections.
    """
    database = about["database"]
    file = filename(FILE_PREFIX, about["created"], FILE_SUFFIX)
    text = f"""Kraken web interface: backup of the sensor configuration (MongoDB)

Created:                {about["created"]}
Web interface version:  {about["webui_version"]}
Database:               {database}
Schema migration:       {about["schema_migration"] or "initial"}

The archive is a dump of the collections {" and ".join(names)}, as mongodump writes it. Restoring it
replaces both collections and their indexes. Other collections are not touched.

    mkdir dump && tar -xzf {file} -C dump
    mongorestore --drop --nsInclude='{database}.*' dump

Into a database of another name:

    mongorestore --drop --nsInclude='{database}.*' --nsFrom='{database}.*' --nsTo='<name>.*' dump

mongorestore connects to localhost:27017. Another server: add --uri='mongodb://<host>:<port>/'.
"""
    return text.encode()


def sign(message: bytes, key: str | bytes | None = None) -> str:
    """Return the signature of a message, in hex: its HMAC-SHA256 with a secret key, by default ``SECRET_KEY``."""
    return salted_hmac(SALT, message, secret=key, algorithm="sha256").hexdigest()


def verify(message: bytes, signature: str) -> None:
    """
    Check the signature of a message against the secret key and the keys that were the secret key before
    (``SECRET_KEY_FALLBACKS``), in constant time.

    Raises
    ------
    BackupFileError
        If the signature is none of them.
    """
    keys = (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
    # Every key is compared, whether an earlier one fits or not
    fits = [constant_time_compare(sign(message, key), signature) for key in keys]
    if not any(fits):
        raise BackupFileError(
            "The signature of the file does not fit: the file was changed or comes from another installation of the "
            "web interface."
        )


def archive_message(files: Mapping[str, bytes]) -> bytes:
    """
    Return what the signature of an archive signs: the files in the order of their names, each as its name (without
    the directory), its length and its content.
    """
    named = sorted((path.rpartition("/")[2], content) for path, content in files.items())
    return b"".join(f"{name}\0{len(content)}\0".encode() + content for name, content in named)


def signed_archive(files: Mapping[str, bytes], created: str) -> bytes:
    """Return a tar archive of the files and :data:`SIGNATURE`, their signature. See :func:`write_archive`."""
    signature = {"algorithm": ALGORITHM, "signature": sign(archive_message(files))}
    return write_archive({**files, SIGNATURE: dump(signature)}, created)


def write_archive(files: Mapping[str, bytes], created: str) -> bytes:
    """
    Return a tar archive of files by their path. The same files and time give the same bytes.

    Parameters
    ----------
    files: Mapping
        The content of the files by path.
    created: str
        The time of the files, see :func:`timestamp`.
    """
    mtime = int(datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path in sorted(files):
            info = tarfile.TarInfo(path)
            info.size, info.mtime, info.mode = len(files[path]), mtime, 0o644
            archive.addfile(info, io.BytesIO(files[path]))
    return buffer.getvalue()


def read_archive(body: bytes, names: Collection[str]) -> tuple[dict[str, Any], dict[str, bytes]]:
    """
    Read a backup archive in memory and check its signature.

    Parameters
    ----------
    body: bytes
        The tar archive, not compressed.
    names: Collection[str]
        The names of the collections.

    Returns
    -------
    tuple
        The content of :data:`ABOUT` and the BSON files of the collections by their name.

    Raises
    ------
    BackupFileError
        If the body is no tar archive, or holds anything but :data:`ABOUT`, :data:`README`, :data:`SIGNATURE` and,
        below one directory, the files of the collections: another file, a link, a file twice. Directories are passed
        over. If the signature is missing or not the one of the files.
    """
    expected = {f"{name}{suffix}" for name in names for suffix in (".bson", ".metadata.json")}
    files: dict[str, bytes] = {}
    directories = set()
    try:
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:") as archive:
            for member in archive:
                directory, _, name = member.name.removeprefix("./").rpartition("/")
                if member.isdir():
                    continue
                top = name in (ABOUT, SIGNATURE, README) and not directory
                known = top or (name in expected and directory and "/" not in directory)
                if not member.isreg() or member.issparse() or not known or name in files:
                    raise BackupFileError(f"The archive is no backup: it has the unexpected entry {member.name!r}.")
                if not top:
                    directories.add(directory)
                # Never more than the archive itself: a regular file is stored as it is
                files[name] = archive.extractfile(member).read()  # type: ignore[union-attr]
    except (tarfile.TarError, EOFError, ValueError) as exc:
        raise BackupFileError(f"The file is no backup: it is no tar archive ({exc}).") from None
    if SIGNATURE not in files:
        raise BackupFileError(
            f"The archive is not signed by this web interface: it has no file {SIGNATURE}. A dump made with mongodump "
            "is restored with mongorestore."
        )
    try:
        signature = json.loads(files.pop(SIGNATURE))["signature"]
    except (ValueError, TypeError, KeyError, RecursionError):
        signature = None
    verify(archive_message(files), signature if isinstance(signature, str) else "")
    if set(files) != expected | {ABOUT, README} or len(directories) != 1:
        raise BackupFileError("The archive is no backup: it must have the files of both collections in one directory.")
    about = parse_file(files.pop(ABOUT))
    return about, {name: files[f"{name}.bson"] for name in names}


def canonical(value: Any) -> str:
    """Return a stored value as Extended JSON with sorted keys: equal for equal values of the same BSON types."""
    return json_util.dumps(from_bson(value), json_options=JSON_OPTIONS, sort_keys=True)


def state_of(stored: Mapping[str, Documents], migration: str | None) -> str:
    """Return the hash of the documents of the collections and the schema migration of a database."""
    documents = [canonical(document) for name in sorted(stored) for _, document in sorted(stored[name].items())]
    return digest(migration or "", *documents)


def loose(value: Any) -> str:
    """Return a value as plain JSON, the same for equal numbers of different integer types, as an index sees them."""
    return json.dumps(to_jsonable_python(from_bson(value), fallback=str, bytes_mode="base64"), sort_keys=True)


def digest(*parts: str | bytes) -> str:
    """Return the SHA-256 hash of the parts, each with its length so that they cannot run into each other."""
    result = hashlib.sha256()
    for part in parts:
        data = part.encode() if isinstance(part, str) else part
        result.update(f"{len(data)}:".encode() + data)
    return result.hexdigest()


def spec_of(collection: str, document: Mapping[str, Any]) -> CollectionSpec | None:
    """Return the spec of a document of a collection, for a sensor the one of its type. None if there is none."""
    for spec in COLLECTIONS.values():
        if spec.collection == collection and all(document.get(key) == value for key, value in spec.filter.items()):
            return spec
    return None


def metadata_of(collection: str) -> Any:
    """Return the metadata of a collection, with its unique indexes."""
    return next(spec.metadata for spec in COLLECTIONS.values() if spec.collection == collection)


def collection_names() -> list[str]:
    """Return the names of the collections of a backup."""
    return list(dict.fromkeys(spec.collection for spec in COLLECTIONS.values()))


def describe(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return a document as an entry of a preview: its id and a name to recognise it by."""
    doc_id = str(from_bson(document.get("_id")))
    label = document.get("label") or document.get("hostname") or ""
    return {"id": doc_id, "label": label if isinstance(label, str) else ""}


def index_keys(collection: str, document: Mapping[str, Any]) -> str:
    """
    Return the values of a document that the unique indexes of its collection look at: the fields of the indexes and of
    their filters. A document that keeps them can be replaced in place.
    """
    paths = sorted(
        {path for index in metadata_of(collection).unique_indexes for path in (*index.fields, *(index.filter or {}))}
    )
    return loose([field_values(document, path) for path in paths])


def validation_messages(spec: CollectionSpec, document: Mapping[str, Any]) -> list[str]:
    """Return why the model of the collection refuses a document, one message per error. Empty if it is valid."""
    data = from_bson(dict(document))
    data["id"] = data.pop("_id", None)
    try:
        spec.model.model_validate(data)
    except ValidationError as exc:
        return [
            f"{'.'.join(str(part) for part in error['loc']) or 'document'}: {error['msg']}"
            for error in json_safe_errors(exc)
        ]
    return []


def duplicates(collection: str, documents: Documents) -> Iterator[tuple[str, str]]:
    """
    Yield the key of every document that shares the value of a unique index of the collection with an earlier one, and
    the message.
    """
    for index in metadata_of(collection).unique_indexes:
        seen: dict[tuple[str, ...], str] = {}
        for key, document in documents.items():
            if not in_scope(document, index.filter or {}):
                continue
            values = [{loose(value) for value in field_values(document, name)} for name in index.fields]
            for combination in itertools.product(*values):
                if seen.setdefault(combination, key) != key:
                    spec = spec_of(collection, document)
                    among = spec.unique_among(index) if spec else ""
                    other = describe(documents[seen[combination]])
                    name = other["label"] or other["id"]
                    yield key, f"{DuplicateKey(index.fields, among)} ({name})"
                    break


@dataclass
class Plan:  # pylint: disable=too-many-instance-attributes  # A plain record
    """
    What a restore changes.

    Parameters
    ----------
    backup: dict
        The parsed file.
    state: str
        The hash of the documents and the schema of the database the plan was made for.
    token: str or None
        The token that confirms the plan, None if the backup has errors.
    added, changed, removed: dict
        By collection: the keys of the documents to insert, to replace and to delete.
    unchanged: dict
        By collection: the number of documents that are the same.
    stored: dict
        By collection: the documents of the database by key.
    errors: list
        The errors of the documents of the backup.
    """

    backup: dict[str, Any]
    state: str
    token: str | None = None
    added: dict[str, list[str]] = field(default_factory=dict)
    changed: dict[str, list[str]] = field(default_factory=dict)
    removed: dict[str, list[str]] = field(default_factory=dict)
    unchanged: dict[str, int] = field(default_factory=dict)
    stored: dict[str, Documents] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)

    def documents(self, collection: str) -> Documents:
        """Return the documents of a collection of the backup by key."""
        return self.backup["collections"][collection]

    def counts(self) -> dict[str, dict[str, int]]:
        """Return the number of documents inserted, replaced and deleted by the title of the collection."""
        return {
            TITLES.get(name, name): {
                "added": len(added),
                "changed": len(self.changed[name]),
                "removed": len(self.removed[name]),
            }
            for name, added in self.added.items()
        }

    def preview(self) -> dict[str, Any]:
        """Return the plan for the page, see :meth:`ConfigBackup.preview`."""

        def changed(name: str, key: str) -> dict[str, Any]:
            new, old = self.documents(name)[key], self.stored[name][key]
            fields = [
                path for path in dict.fromkeys((*old, *new)) if canonical(old.get(path)) != canonical(new.get(path))
            ]
            return describe(new) | {"details": ", ".join(fields)}

        sections = [
            {
                "title": TITLES.get(name, name),
                "added": [describe(self.documents(name)[key]) for key in added],
                "changed": [changed(name, key) for key in self.changed[name]],
                "removed": [describe(self.stored[name][key]) for key in self.removed[name]],
                "unchanged": self.unchanged[name],
            }
            for name, added in self.added.items()
        ]
        about = {key: self.backup.get(key) for key in ("created", "webui_version", "schema_migration")}
        return {"backup": about, "sections": sections, "errors": self.errors, "token": self.token}


class _Unreachable(Exception):
    """Carries a failed server selection out of a transaction, past the retries of pymongo."""


def run_transaction(client: Any, callback: Callable[[Any], Any]) -> Any:
    """
    Run ``callback(session)`` in a transaction of a MongoDB client and return its result. pymongo repeats a transaction
    for two minutes as long as its error is transient. A database that cannot be reached within the timeout of the
    client is such an error: it ends the transaction at the first attempt instead.
    """

    def guarded(session: Any) -> Any:
        try:
            return callback(session)
        except pymongo.errors.ServerSelectionTimeoutError as exc:
            raise _Unreachable(exc) from exc

    with client.start_session() as session:
        try:
            return session.with_transaction(guarded)
        except _Unreachable as unreachable:
            raise unreachable.args[0] from None


class ConfigBackup:
    """
    Backup and restore of the configuration database, see the module docstring.

    Parameters
    ----------
    client: pymongo.MongoClient
        The (sync) MongoDB client.
    database_name: str
        The name of the database.
    transaction: callable, default=run_transaction
        Runs ``callback(session)`` in a transaction of the client.
    enabled_rows: callable or None, default=None
        Returns the sensors, of those given, with an enabled row in the sensor data database, see
        :meth:`configdb.data_backup.SensorsBackup.enabled`. None: the previews do not look for them.
    """

    def __init__(
        self,
        client: Any,
        database_name: str,
        transaction: Transaction = run_transaction,
        enabled_rows: EnabledRows | None = None,
    ) -> None:
        self.client = client
        self.database_name = database_name
        self.database = client[database_name]
        self.transaction = transaction
        self.enabled_rows = enabled_rows

    def _read(self, session: Any) -> tuple[dict[str, Documents], str | None]:
        """Return the documents of the collections by key, and the schema migration the database is on."""
        stored = {
            name: {canonical(document["_id"]): document for document in self.database[name].find({}, session=session)}
            for name in collection_names()
        }
        log = self.database[MIGRATIONS_LOG].find_one({"is_current": True}, session=session)
        return stored, None if log is None else log["name"]

    def _run(self, callback: Callable[[Any], Any]) -> Any:
        """
        Run a callback in a transaction.

        Raises
        ------
        DatabaseUnavailable
        DatabaseRefused
        """
        try:
            return self.transaction(self.client, callback)
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc

    def _indexes(self, name: str) -> bytes:
        """Return the metadata file of a collection as ``mongodump`` writes it: its indexes."""
        indexes = [dict(index) for index in self.database[name].list_indexes()]
        metadata = {"indexes": indexes, "collectionName": name, "type": "collection"}
        return json_util.dumps(metadata, json_options=JSON_OPTIONS).encode()

    def export(self) -> tuple[str, bytes]:
        """
        Make the backup of the database. The documents are read in one transaction.

        Returns
        -------
        tuple
            When the backup was made (see :func:`timestamp`) and the tar archive, not compressed.

        Raises
        ------
        InvalidDocuments
            If a document is invalid, like in a backup that is restored. No backup is made.
        DatabaseUnavailable
        DatabaseRefused
        """
        stored, migration = self._run(self._read)
        if errors := self._errors(stored):
            raise InvalidDocuments(errors)
        about = header() | {"database": self.database_name, "schema_migration": migration}
        files = {ABOUT: dump(about), README: readme(about, list(stored))}
        try:
            for name, documents in stored.items():
                path = f"{self.database_name}/{name}"
                files[f"{path}.bson"] = b"".join(bson.encode(to_bson(document)) for document in documents.values())
                files[f"{path}.metadata.json"] = self._indexes(name)
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        return about["created"], signed_archive(files, about["created"])

    @staticmethod
    def _parse(body: bytes) -> dict[str, Any]:
        """
        Parse a backup archive. Its collections become the documents by key.

        Raises
        ------
        BackupFileError
        """
        data, files = read_archive(body, collection_names())
        options: CodecOptions[dict[str, Any]] = CodecOptions(uuid_representation=UuidRepresentation.STANDARD)
        collections = {}
        for name, content in files.items():
            try:
                documents = bson.decode_all(content, options)
            except (bson.errors.BSONError, ValueError, TypeError) as exc:
                raise BackupFileError(f"The file {name}.bson of the archive is damaged: {exc}.") from None
            if not all("_id" in document for document in documents):
                raise BackupFileError(f"A document of {name}.bson of the archive has no _id.")
            collections[name] = {canonical(document["_id"]): document for document in documents}
            if len(collections[name]) != len(documents):
                raise BackupFileError(f"The file {name}.bson of the archive has two documents with the same _id.")
        return data | {"collections": collections}

    @staticmethod
    def _errors(collections: Mapping[str, Documents]) -> list[dict[str, Any]]:
        """
        Return the errors of the documents of a backup or of the database, by collection and key: invalid documents and
        shared values of unique indexes.
        """
        errors = []
        for name, documents in collections.items():
            messages: dict[str, list[str]] = {}
            for key, document in documents.items():
                spec = spec_of(name, document)
                if spec is None:
                    messages[key] = [f"Unknown type {document.get('type')!r}."]
                elif found := validation_messages(spec, document):
                    messages[key] = found
            for key, message in duplicates(name, documents):
                messages.setdefault(key, []).append(message)
            errors += [
                describe(documents[key]) | {"section": TITLES.get(name, name), "messages": found}
                for key, found in messages.items()
            ]
        return errors

    def _plan(self, body: bytes, session: Any = None) -> Plan:
        """
        Compare a backup file with the database.

        Raises
        ------
        BackupFileError
            Also if the backup has another schema than the database.
        """
        backup = self._parse(body)
        stored, migration = self._read(session)
        if backup.get("schema_migration") != migration:
            raise BackupFileError(
                f"The backup has the schema {backup.get('schema_migration') or 'initial'}, the database the schema "
                f"{migration or 'initial'}. A backup can only be restored to a database of its schema."
            )
        plan = Plan(backup, state_of(stored, migration), stored=stored, errors=self._errors(backup["collections"]))
        for name, documents in backup["collections"].items():
            texts = {key: canonical(document) for key, document in stored[name].items()}
            plan.added[name] = [key for key in documents if key not in texts]
            plan.changed[name] = [key for key in documents if key in texts and canonical(documents[key]) != texts[key]]
            plan.removed[name] = [key for key in texts if key not in documents]
            plan.unchanged[name] = len(documents) - len(plan.added[name]) - len(plan.changed[name])
        if not plan.errors:
            plan.token = digest(body, plan.state)
        return plan

    def preview(self, body: bytes) -> dict[str, Any]:
        """
        Tell what restoring a backup file would change. Nothing is written.

        Returns
        -------
        dict
            ``{"backup": {"created", "webui_version", "schema_migration"}, "sections": [...], "errors": [...],
            "token": str or None}``. A section is ``{"title", "added", "changed", "removed", "unchanged"}`` of
            a collection: lists of ``{"id", "label"}`` (``"details"`` names the changed fields) and the number of
            unchanged documents. An error is ``{"id", "label", "section", "messages"}``. The token confirms the
            restore; it is None if the backup has errors. ``"enabled_rows"`` is ``{"sensors": [{"id", "label"}],
            "reason": str or None}``: the sensors the restore removes whose rows in the sensor data database stay
            enabled, or why that is not known.

        Raises
        ------
        BackupFileError
        DatabaseUnavailable
        DatabaseRefused
        """
        try:
            return self._preview(self._plan(body))
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc

    def _preview(self, plan: Plan) -> dict[str, Any]:
        """Return the preview of a plan with the removed sensors whose rows stay enabled."""
        removed = {}
        for name, keys in plan.removed.items():
            for document in (plan.stored[name][key] for key in keys):
                spec, doc_id = spec_of(name, document), from_bson(document["_id"])
                if spec is not None and has_channels(spec.model) and isinstance(doc_id, UUID):
                    removed[doc_id] = document
        enabled: set[UUID] = set()
        reason = None
        if removed and self.enabled_rows is not None:
            try:
                enabled = self.enabled_rows(list(removed))
            except DataDatabaseNotConfigured:
                pass  # No rows at all
            except DataDatabaseError as exc:
                reason = str(exc)
        sensors = [describe(document) for doc_id, document in removed.items() if doc_id in enabled]
        return plan.preview() | {"enabled_rows": {"sensors": sensors, "reason": reason}}

    def _apply(self, plan: Plan, session: Any) -> None:
        """Write the changes of a plan in the transaction of `session`, if the database is still as planned."""
        if state_of(*self._read(session)) != plan.state:
            raise DatabaseChanged()
        for name in plan.added:
            collection, documents, stored = self.database[name], plan.documents(name), plan.stored[name]
            # A document whose values of a unique index change is deleted and inserted: replaced in place, it could
            # meet the old values of a document replaced later.
            moved = [
                key for key in plan.changed[name] if index_keys(name, documents[key]) != index_keys(name, stored[key])
            ]
            deleted = [stored[key]["_id"] for key in (*plan.removed[name], *moved)]
            if deleted:
                collection.delete_many({"_id": {"$in": deleted}}, session=session)
            for key in plan.changed[name]:
                if key not in moved:
                    collection.replace_one({"_id": stored[key]["_id"]}, to_bson(documents[key]), session=session)
            inserted = [to_bson(documents[key]) for key in (*plan.added[name], *moved)]
            if inserted:
                collection.insert_many(inserted, session=session)

    @staticmethod
    def _writers(plan: Plan, user: str | None) -> list[tuple[str, str, str | None, str | None]]:
        """
        Remember the user as the writer of the changes of a plan, see :func:`configdb.changes.remember_writer`.

        Returns
        -------
        list
            The entries to set back if the restore fails: slug, id, revision and the writer remembered before.
        """
        entries = []
        for name in plan.added:
            written = [(plan.documents(name)[key], False) for key in (*plan.added[name], *plan.changed[name])]
            removed = [(plan.stored[name][key], True) for key in plan.removed[name]]
            for document, deleted in (*written, *removed):
                spec = spec_of(name, document)
                if spec is None:  # A stored document of an unknown type
                    continue
                revision = None if deleted else compute_revision(document)
                doc_id = str(from_bson(document["_id"]))
                entries.append((spec.slug, doc_id, revision, remember_writer(spec.slug, doc_id, revision, user)))
        return entries

    def restore(self, body: bytes, token: str, user: str | None = None) -> dict[str, dict[str, int]]:
        """
        Replace the documents of the database by those of a backup file, in one transaction.

        Parameters
        ----------
        body: bytes
            The backup file.
        token: str
            The token of the preview of the file.
        user: str or None, default=None
            The id of the user who restores the backup, see :func:`configdb.changes.remember_writer`.

        Returns
        -------
        dict
            By the title of the collection: the number of documents ``added``, ``changed`` and ``removed``.

        Raises
        ------
        BackupFileError
        StaleRestore
            If the token is not the one of the preview as it is now. Nothing was changed.
        DatabaseUnavailable
        DatabaseRefused
            Also without a replica set, which the transaction needs.
        """
        try:
            plan = self._plan(body)
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        if plan.token is None or plan.token != token:
            raise StaleRestore(self._preview(plan))
        writers = self._writers(plan, user)
        try:
            self._run(lambda session: self._apply(plan, session))
        except (DatabaseChanged, RepositoryError) as exc:
            for slug, doc_id, revision, previous in writers:
                restore_writer(slug, doc_id, revision, user, previous)
            if isinstance(exc, DatabaseChanged):
                raise StaleRestore(self.preview(body)) from None
            raise
        return plan.counts()
