"""
Access to the sensor configuration database (MongoDB) of the Kraken sensor daemon.

All documents are validated with the models in :mod:`configdb.schema` before they are written. The documents returned
are JSON-safe dicts: the MongoDB ``_id`` is returned as ``"id"``, UUIDs as strings and datetimes in ISO 8601 format.
Documents in the database that do not validate are still returned, but carry the validation errors in the key
``"_invalid"``.

Every document returned carries its revision in the key ``"_revision"``, a hash of the document as stored (see
:func:`compute_revision`). Updates and deletions can be made conditional on the revision (optimistic locking): they
fail with :class:`RevisionMismatch` if the document was changed in the meantime. The users who write documents are
remembered and the writes are published to the change hub, see :mod:`configdb.changes`.

The ``database`` sections of the channels of the sensors are the rows of the channels in the sensor data database, see
:mod:`configdb.datadb`. They are read with a sensor and written after it was saved. The sensors returned by
:meth:`ConfigRepository.get`, :meth:`ConfigRepository.create` and :meth:`ConfigRepository.update` carry the key
``"_data_db"``: ``{"available": bool, "configured": bool, "reason": str or None}``. If the sensor data database is not
available, the sections are left out and the rows are not changed; the configuration is saved all the same.

UUIDs are stored as BSON binary subtype 4, like the daemon does with ``uuidRepresentation="standard"``. They are
converted explicitly, so that the repository works independent of the UUID representation configured for the client.
"""

import copy
import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import bson
import bson.errors
import pymongo
import pymongo.errors
from bson import Binary
from bson.binary import UUID_SUBTYPE
from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from service import effective, mongo_uri
from service.connection import missing_actions

from . import status
from .changes import lookup_writer, publish_local_change, remember_writer, restore_writer, writer_label
from .datadb import (
    ChannelState,
    DataDatabase,
    DataDatabaseError,
    DataDatabaseNotConfigured,
    has_channels,
    insert_states,
    requested_states,
)
from .schema import COLLECTIONS, CollectionSpec, DeviceDocument

# Fields set by the server. They are ignored in the data passed to create and update.
SERVER_FIELDS = ("id", "date_created", "date_modified", "_revision", "_data_db")
# The number of hex digits of a revision.
REVISION_LENGTH = 16

logger = logging.getLogger(__name__)


class RepositoryError(Exception):
    """The base class of all errors raised by the repository."""


class UnknownCollection(RepositoryError):
    """There is no collection with the given slug."""


class DocumentNotFound(RepositoryError):
    """There is no document with the given id."""


class DatabaseUnavailable(RepositoryError):
    """The database cannot be reached."""


class DatabaseRefused(RepositoryError):
    """
    The database was reached but refused the request, e.g. the user may not write or the authentication failed. The
    message says why, see :func:`database_error`.
    """


# The command that MongoDB echoes in some error messages
COMMAND_DUMP = re.compile(r"command \{ (\w+): .*\}", re.DOTALL)

# pymongo appends the whole answer of the server to some messages
FULL_ERROR = re.compile(r", full error: .*$", re.DOTALL)

# Writes to a secondary member of a replica set, e.g. with directConnection=true in the host
NOT_PRIMARY_MESSAGE = (
    "The configuration database cannot save changes: the web interface is connected to a secondary member of a "
    "replica set, which is read-only. Connect to the replica set instead: remove directConnection=true from the host "
    "on the settings page, or list its members, e.g. mongodb://host1,host2/?replicaSet=rs0. If the replica set is "
    "electing a new primary, try again in a few seconds."
)

# MongoDB error codes with a hint for the administrator
UNAUTHORIZED = 13
AUTHENTICATION_FAILED = 18


def database_error(exc: pymongo.errors.PyMongoError, database_name: str) -> RepositoryError:
    """
    Classify an error of pymongo.

    Parameters
    ----------
    exc: pymongo.errors.PyMongoError
        The error.
    database_name: str
        The name of the configuration database, for the hints.

    Returns
    -------
    RepositoryError
        :class:`DatabaseRefused` if the server answered with an error (:class:`pymongo.errors.OperationFailure`), with
        the reason of the server and a hint for missing privileges or failed authentication, or if a write went to a
        secondary member of a replica set. Otherwise :class:`DatabaseUnavailable`, e.g. if the server cannot be
        reached; the answer of the server that pymongo appends is left out.
    """
    if isinstance(exc, pymongo.errors.NotPrimaryError):
        return DatabaseRefused(NOT_PRIMARY_MESSAGE)
    if not isinstance(exc, pymongo.errors.OperationFailure):
        return DatabaseUnavailable(FULL_ERROR.sub("", str(exc)))
    details = exc.details or {}
    # "... to execute command { insert: "Host", ordered: true, lsid: ... }" -> "... to execute command insert"
    reason = COMMAND_DUMP.sub(r"command \1", details.get("errmsg") or str(exc))
    name = details.get("codeName") or f"error {exc.code}"
    message = f"The configuration database refused the request ({name}): {reason.rstrip('.')}."
    if exc.code == UNAUTHORIZED:
        message += f" The database user needs the role readWrite on the database {database_name}."
    elif exc.code == AUTHENTICATION_FAILED:
        message += " Check the username and password of the configuration database on the settings page."
    return DatabaseRefused(message)


class DuplicateKey(RepositoryError):
    """
    The document violates a unique index of the collection.

    Parameters
    ----------
    fields: tuple[str, ...]
        The fields of the unique index.
    among: str, default=""
        The human readable name of the documents among which the fields are unique (``CollectionSpec.unique_among``),
        empty if they are unique among all documents.
    """

    def __init__(self, fields: tuple[str, ...], among: str = "") -> None:
        if among:
            message = f"Another of the {among} has the same {', '.join(fields)}."
        else:
            message = f"A document with the same {', '.join(fields)} already exists."
        super().__init__(message)
        self.fields = fields
        self.among = among


class RevisionMismatch(RepositoryError):
    """
    The document was changed since the revision the caller expected.

    Parameters
    ----------
    document: dict
        The current JSON-safe document, including its ``"_revision"``.
    changed_by: str or None, default=None
        The username of the user of the web interface who wrote the current revision (see
        :func:`configdb.changes.writer_label`), None if unknown.
    """

    def __init__(self, document: dict[str, Any], changed_by: str | None = None) -> None:
        super().__init__("The document was changed by someone else.")
        self.document = document
        self.changed_by = changed_by


class ValidationFailed(RepositoryError):
    """
    The document does not match the schema of the collection.

    Parameters
    ----------
    errors: list[dict]
        The JSON-safe validation errors, see :func:`json_safe_errors`.
    """

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("The document is invalid.")
        self.errors = errors


# Errors pydantic reports in addition to the real ones: a field filled in by a default factory that takes the other
# fields (the dates of a document) is reported as soon as any other field is invalid. Nobody can correct it.
FOLLOW_UP_ERRORS = frozenset({"default_factory_not_called"})


def json_safe_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """
    Convert the errors of a pydantic validation error to JSON-safe dicts. The errors that only follow from another
    one (:data:`FOLLOW_UP_ERRORS`) are left out.

    Parameters
    ----------
    exc: ValidationError
        The exception raised by pydantic.

    Returns
    -------
    list[dict]
        The errors with the keys ``type``, ``loc``, ``msg``, ``input`` and (optionally) ``ctx``.
    """
    errors = [error for error in exc.errors(include_url=False) if error["type"] not in FOLLOW_UP_ERRORS]
    return to_jsonable_python(errors, fallback=str, bytes_mode="base64")


def to_bson(value: Any) -> Any:
    """
    Recursively convert UUIDs to BSON binaries of subtype 4 (standard representation).

    Datetimes are truncated to milliseconds, the precision of BSON.
    """
    if isinstance(value, UUID):
        return Binary.from_uuid(value)
    if isinstance(value, datetime):
        return value.replace(microsecond=value.microsecond // 1000 * 1000)
    if isinstance(value, dict):
        return {key: to_bson(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_bson(item) for item in value]
    return value


def from_bson(value: Any) -> Any:
    """Recursively convert BSON UUID binaries to UUIDs and naive datetimes (as stored by MongoDB) to UTC datetimes."""
    if isinstance(value, Binary) and value.subtype == UUID_SUBTYPE:
        return value.as_uuid()
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    if isinstance(value, dict):
        return {key: from_bson(item) for key, item in value.items()}
    if isinstance(value, list):
        return [from_bson(item) for item in value]
    return value


def compute_revision(raw: Mapping[str, Any]) -> str:
    """
    Compute the revision of a document as stored in the database.

    The revision is the start of the SHA-256 hash of a canonical JSON representation of the document: the document is
    normalised with :func:`from_bson` (so that UUIDs read as :class:`uuid.UUID` or as BSON binaries of subtype 4, and
    naive or timezone-aware UTC datetimes give the same result, whatever the options of the client), converted to
    JSON-safe values and serialised with sorted keys. The revision is thus the same for a document read with
    ``find()``, received from a change stream or just written, in every process, and it changes with any change of the
    stored document, including changes made outside the web interface that do not touch ``date_modified``.

    Parameters
    ----------
    raw: Mapping
        The document as stored, including ``_id``.

    Returns
    -------
    str
        The revision, :data:`REVISION_LENGTH` hex digits.
    """
    data = to_jsonable_python(from_bson(dict(raw)), fallback=str, bytes_mode="base64")
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:REVISION_LENGTH]


def parse_revision(value: str) -> str:
    """
    Extract the revision from the value of an ``If-Match`` header.

    Parameters
    ----------
    value: str
        The header value, either the quoted entity tag (``"<revision>"``) or the bare revision. A weak entity tag
        (``W/"<revision>"``) counts like the strong one: proxies that compress the responses, e.g. nginx, turn the
        ``ETag`` into a weak one, which the browser then sends back.

    Returns
    -------
    str
        The revision without ``W/``, quotes and surrounding whitespace.
    """
    value = value.strip().removeprefix("W/")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value


def version_filter(raw: Mapping[str, Any]) -> dict[str, Any]:
    """
    Return a query that only matches the given version of a stored document.

    Used for the compare-and-swap of conditional writes: ``replace_one`` and ``delete_one`` with this filter only
    change the document if it is still exactly the one the revision was checked against, in a single atomic operation
    of the server. If another writer changed the document in between, nothing matches and nothing is written.

    The filter compares the whole document (``$$ROOT``) with the version read before. This is exact, unlike a filter
    on every top-level field, which would miss added fields and match arrays by their elements. The stored version is
    wrapped in ``$literal``, so that strings starting with ``$`` in it are not taken as field paths. It does not
    depend on a version field, which neither the daemon nor mongosh would update. The ``_id`` lets the server use the
    index. Numbers of different BSON types but the same value (e.g. ``1`` and ``1.0``) compare equal; such a change,
    made in the few milliseconds between the read and the write, would go unnoticed.

    Parameters
    ----------
    raw: Mapping
        The document as read from the database with the same client.

    Returns
    -------
    dict
        The query.
    """
    return {"_id": raw["_id"], "$expr": {"$eq": ["$$ROOT", {"$literal": dict(raw)}]}}


def _parse_uuid(doc_id: UUID | str) -> UUID:
    """Return the document id as a UUID. Ids that are not UUIDs cannot exist."""
    if isinstance(doc_id, UUID):
        return doc_id
    try:
        return UUID(doc_id)
    except ValueError:
        raise DocumentNotFound(f"No document with id {doc_id!r}.") from None


class ConfigRepository:
    """
    Read and write the documents of the configuration database.

    Parameters
    ----------
    client: pymongo.MongoClient
        The (sync) MongoDB client.
    database_name: str
        The name of the database, ``sensor_config`` by default for the daemon.
    data_database: DataDatabase or None, default=None
        The sensor data database with the rows of the channels. Defaults to one with the effective settings.
    """

    def __init__(self, client: Any, database_name: str, data_database: DataDatabase | None = None) -> None:
        self.client = client
        self.database_name = database_name
        self.database = client[database_name]
        self.data_database = data_database or DataDatabase()

    @staticmethod
    def _with_rows(
        spec: CollectionSpec, document: dict[str, Any], rows: Callable[[], dict[int, ChannelState]]
    ) -> dict[str, Any]:
        """
        Return a copy of a sensor with the ``database`` sections of its channels and ``"_data_db"``.

        Parameters
        ----------
        spec: CollectionSpec
            The collection. Documents of collections without channels are returned as they are.
        document: dict
            The JSON-safe document.
        rows: callable
            Reads or writes the rows and returns their state by sid, see :class:`configdb.datadb.DataDatabase`.
        """
        if not has_channels(spec.model):
            return document
        document = copy.deepcopy(document)
        try:
            states = rows()
        except DataDatabaseError as exc:
            logger.warning("The sensor data database is unavailable: %s", exc)
            configured = not isinstance(exc, DataDatabaseNotConfigured)
            document["_data_db"] = {"available": False, "configured": configured, "reason": str(exc)}
            return document
        insert_states(spec.model, document, states)
        document["_data_db"] = {"available": True, "configured": True, "reason": None}
        return document

    @staticmethod
    def spec(slug: str) -> CollectionSpec:
        """
        Look up a collection by its slug.

        Raises
        ------
        UnknownCollection
            If there is no collection with this slug.
        """
        try:
            return COLLECTIONS[slug]
        except KeyError:
            raise UnknownCollection(f"Unknown collection {slug!r}.") from None

    def _collection(self, spec: CollectionSpec) -> Any:
        return self.database[spec.collection]

    @staticmethod
    def _read(spec: CollectionSpec, raw: dict[str, Any]) -> dict[str, Any]:
        """Convert a document read from the database to a JSON-safe dict, marking invalid documents."""
        data = from_bson(raw)
        data["id"] = data.pop("_id", None)
        try:
            result = spec.model.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            result = to_jsonable_python(data, fallback=str, bytes_mode="base64")
            result["_invalid"] = json_safe_errors(exc)
        result["_revision"] = compute_revision(raw)
        return result

    @classmethod
    def read_document(cls, slug: str, raw: Mapping[str, Any]) -> dict[str, Any]:
        """
        Convert a document as stored in the database to the JSON-safe document returned by the API.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        raw: Mapping
            The stored document, e.g. the ``fullDocument`` of a change stream event.

        Returns
        -------
        dict
            The JSON-safe document including ``"_revision"``. Invalid documents carry the key ``"_invalid"``.

        Raises
        ------
        UnknownCollection
        """
        return cls._read(cls.spec(slug), dict(raw))

    @staticmethod
    def _validate(spec: CollectionSpec, data: dict[str, Any]) -> DeviceDocument:
        try:
            return spec.model.model_validate(data)
        except ValidationError as exc:
            raise ValidationFailed(json_safe_errors(exc)) from None

    def _check_unique(self, spec: CollectionSpec, document: dict[str, Any]) -> None:
        """
        Check the unique index of the collection, so that it is enforced even if the index does not exist.

        With a ``unique_filter`` (of plain field values), the fields are only unique among the documents that match it:
        a document that does not match is not checked, and only the documents that match are compared with.
        """
        if not spec.unique_fields:
            return
        scope = spec.unique_filter or {}
        if any(document.get(field) != value for field, value in scope.items()):
            return
        query = {field: document[field] for field in spec.unique_fields} | scope
        query["_id"] = {"$ne": document["_id"]}
        if self._collection(spec).find_one(query, projection=["_id"]) is not None:
            raise DuplicateKey(spec.unique_fields, spec.unique_among)

    def _conflict(self, spec: CollectionSpec, doc_id: UUID) -> RepositoryError:
        """
        Return the error for a conditional write that matched nothing: either the document was deleted or changed.
        """
        try:
            raw = self._find_raw(spec, doc_id)
        except DocumentNotFound as exc:
            return exc
        return self._mismatch(spec, raw)

    def _mismatch(self, spec: CollectionSpec, raw: dict[str, Any]) -> RevisionMismatch:
        """Return the error for a stored document that has another revision than expected."""
        document = self._read(spec, raw)
        writer = lookup_writer(spec.slug, str(document["id"]), document["_revision"])
        return RevisionMismatch(document, writer_label(writer))

    def _check_revision(self, spec: CollectionSpec, raw: dict[str, Any], revision: str | None) -> None:
        """Raise :class:`RevisionMismatch` if a revision is expected and the stored document has another one."""
        if revision is not None and parse_revision(revision) != compute_revision(raw):
            raise self._mismatch(spec, raw)

    def _write(
        self,
        spec: CollectionSpec,
        model: DeviceDocument,
        user: str | None,
        replace_filter: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Insert or replace a validated document, then write the rows of its channels in the sensor data database.

        Parameters
        ----------
        spec: CollectionSpec
            The collection.
        model: DeviceDocument
            The validated document.
        user: str or None
            The id of the user who writes the document.
        replace_filter: dict or None, default=None
            None to insert the document. Otherwise the query of the stored document that is replaced, either its
            ``_id`` or a :func:`version_filter`. If nothing matches, :class:`DocumentNotFound` or
            :class:`RevisionMismatch` is raised, depending on whether the document still exists.
        """
        document = model.model_dump(mode="python")
        document["_id"] = document.pop("id")
        document = to_bson(document)
        try:
            bson.encode(document)
        except (bson.errors.BSONError, OverflowError) as exc:
            # A value that BSON cannot hold, e.g. an integer of more than 8 bytes: the driver would refuse it with
            # an error that is none of the database
            message = f"The database cannot store the document: {exc}."
            raise ValidationFailed([{"type": "value_error", "loc": [], "msg": message, "input": None}]) from None
        result = self._read(spec, document)
        # Remember the writer before writing: the change stream event can arrive before this method returns.
        remember_writer(spec.slug, result["id"], result["_revision"], user)
        try:
            self._check_unique(spec, document)
            if replace_filter is not None:
                if self._collection(spec).replace_one(replace_filter, document).matched_count == 0:
                    raise self._conflict(spec, model.id)
            else:
                if spec.id_from_device and self._collection(spec).find_one({"_id": document["_id"]}, ["_id"]):
                    raise DuplicateKey(("id",))  # a config of this device exists already
                self._collection(spec).insert_one(document)
        except pymongo.errors.DuplicateKeyError:
            raise DuplicateKey(spec.unique_fields, spec.unique_among) from None
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        publish_local_change("insert" if replace_filter is None else "update", spec.slug, result["id"], result)
        states = requested_states(model)
        return self._with_rows(spec, result, lambda: self.data_database.write(model.id, states))

    def _find_raw(self, spec: CollectionSpec, doc_id: UUID) -> dict[str, Any]:
        try:
            raw = self._collection(spec).find_one({"_id": Binary.from_uuid(doc_id)})
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        if raw is None:
            raise DocumentNotFound(f"No document with id {doc_id}.")
        return raw

    def list(self, slug: str) -> list[dict[str, Any]]:
        """
        Return all documents of a collection.

        Parameters
        ----------
        slug: str
            The slug of the collection, see :data:`configdb.schema.COLLECTIONS`.

        Returns
        -------
        list[dict]
            The JSON-safe documents. Invalid documents carry the key ``"_invalid"``.

        Raises
        ------
        UnknownCollection
        DatabaseUnavailable
        DatabaseRefused
        """
        spec = self.spec(slug)
        try:
            documents = list(self._collection(spec).find())
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        return [self._read(spec, document) for document in documents]

    def get(self, slug: str, doc_id: UUID | str) -> dict[str, Any]:
        """
        Return a single document. Sensors carry the ``database`` sections of their channels and ``"_data_db"``, see the
        module docstring.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        DatabaseUnavailable
        DatabaseRefused
        """
        spec = self.spec(slug)
        uuid = _parse_uuid(doc_id)
        return self._with_rows(
            spec, self._read(spec, self._find_raw(spec, uuid)), lambda: self.data_database.read(uuid)
        )

    def create(self, slug: str, data: dict[str, Any], *, user: str | None = None) -> dict[str, Any]:
        """
        Validate and insert a new document. The id and the timestamps are created by the server, except for the id of a
        collection whose documents are found by the uuid of their device (``id_from_device``): it is taken from
        ``data``, if given.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        data: dict
            The fields of the document. ``date_created``, ``date_modified`` and ``_revision`` are ignored, ``id`` too,
            unless the collection takes it from the device.
        user: str or None, default=None
            The id of the user of the web interface who creates the document, see
            :func:`configdb.changes.remember_writer`.

        Returns
        -------
        dict
            The JSON-safe document as stored, including ``"_revision"``. Sensors carry the ``database`` sections of
            their channels and ``"_data_db"``, see the module docstring.

        Raises
        ------
        UnknownCollection
        ValidationFailed
        DuplicateKey
        DatabaseUnavailable
        DatabaseRefused
        """
        spec = self.spec(slug)
        # The id of a device is validated with the other fields (a UUID, see _validate) and checked for duplicates in
        # _write. It need not belong to a device that is online: a config may be created before its device connects.
        given_id = data.get("id") if spec.id_from_device else None
        data = {key: value for key, value in data.items() if key not in SERVER_FIELDS}
        if given_id is not None:
            data["id"] = given_id
        return self._write(spec, self._validate(spec, data), user)

    def update(  # pylint: disable=too-many-arguments
        self,
        slug: str,
        doc_id: UUID | str,
        data: dict[str, Any],
        partial: bool = False,
        *,
        revision: str | None = None,
        user: str | None = None,
    ) -> dict[str, Any]:
        """
        Validate and replace a document. The creation date is kept, the modification date is set to now.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: UUID or str
            The id of the document.
        data: dict
            The fields of the document. ``id``, ``date_created``, ``date_modified`` and ``_revision`` are ignored.
        partial: bool
            If True, only the (top level) fields given in ``data`` are changed, otherwise ``data`` replaces the
            document.
        revision: str or None, default=None
            The revision the caller based the change on (quotes are stripped). If given, the document is only
            replaced if it still has this revision; the check and the replacement are atomic, see
            :func:`version_filter`. If None, the document is replaced unconditionally.
        user: str or None, default=None
            The id of the user of the web interface who changes the document, see
            :func:`configdb.changes.remember_writer`.

        Returns
        -------
        dict
            The JSON-safe document as stored, including ``"_revision"``. Sensors carry the ``database`` sections of
            their channels and ``"_data_db"``, see the module docstring.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        RevisionMismatch
            If a revision was given and the document has another one. The revision is checked before the data is
            validated.
        ValidationFailed
        DuplicateKey
        DatabaseUnavailable
        DatabaseRefused
        """
        spec = self.spec(slug)
        uuid = _parse_uuid(doc_id)
        raw = self._find_raw(spec, uuid)
        self._check_revision(spec, raw, revision)
        existing = from_bson(raw)
        existing.pop("_id")
        data = {key: value for key, value in data.items() if key not in SERVER_FIELDS}
        if partial:
            data = {key: value for key, value in existing.items() if key not in SERVER_FIELDS} | data
        data["id"] = uuid
        if "date_created" in existing:
            data["date_created"] = existing["date_created"]
        data["date_modified"] = datetime.now(UTC)
        # Without a revision, the document is replaced whatever happened since it was read above, like before.
        replace_filter = version_filter(raw) if revision is not None else {"_id": raw["_id"]}
        return self._write(spec, self._validate(spec, data), user, replace_filter)

    def delete(self, slug: str, doc_id: UUID | str, *, revision: str | None = None, user: str | None = None) -> None:
        """
        Delete a document. The rows of the channels of a sensor are disabled, unless the sensor data database is not
        available.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: UUID or str
            The id of the document.
        revision: str or None, default=None
            The revision the caller expects (quotes are stripped). If given, the document is only deleted if it still
            has this revision; the check and the deletion are atomic, see :func:`version_filter`. If None, the
            document is deleted unconditionally.
        user: str or None, default=None
            The id of the user of the web interface who deletes the document, see
            :func:`configdb.changes.remember_writer`.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        RevisionMismatch
            If a revision was given and the document has another one.
        DatabaseUnavailable
        DatabaseRefused
        """
        spec = self.spec(slug)
        uuid = _parse_uuid(doc_id)
        raw = self._find_raw(spec, uuid)
        query: dict[str, Any] = {"_id": raw["_id"]}
        if revision is not None:
            self._check_revision(spec, raw, revision)
            query = version_filter(raw)
        # Remember the writer before deleting: the change stream event can arrive before this method returns. A failed
        # deletion sets the entry back to what it was, else a later deletion of the document, e.g. outside the web
        # interface, would be attributed to this user, and the user of an earlier deletion would be lost.
        previous = remember_writer(slug, str(uuid), None, user)
        try:
            try:
                result = self._collection(spec).delete_one(query)
            except pymongo.errors.PyMongoError as exc:
                raise database_error(exc, self.database_name) from exc
            if result.deleted_count == 0:
                raise self._conflict(spec, uuid)
        except Exception:
            restore_writer(slug, str(uuid), None, user, previous)
            raise
        publish_local_change("delete", slug, str(uuid), None)
        if has_channels(spec.model):
            try:
                self.data_database.disable(uuid)
            except DataDatabaseError as exc:
                logger.warning("The rows of the deleted sensor %s were not disabled: %s", uuid, exc)


def write_problem(client: pymongo.MongoClient[Any], database: str) -> str | None:
    """
    Return why the user of `client` may not change `database`, or None if it may (or the server does not check access).

    Parameters
    ----------
    client: pymongo.MongoClient
        A connected client.
    database: str
        The name of the configuration database.

    Returns
    -------
    str or None
        A short hint for the administrator, shown as the status of the database (see :mod:`configdb.status`).
    """
    privileges = client[database].command({"connectionStatus": 1, "showPrivileges": True})
    missing = missing_actions(privileges, database)
    if not missing:
        return None
    return f"The user may not change the database {database} (missing: {', '.join(missing)}). Grant it readWrite."


def client_options(config: Mapping[str, Any]) -> dict[str, Any]:
    """
    Return the options of the MongoDB client, configured like the client of the daemon.

    Parameters
    ----------
    config: Mapping
        The settings of the configuration database, see :func:`service.effective.config_database_settings`.

    Returns
    -------
    dict
        The keyword arguments of :class:`pymongo.MongoClient` or :class:`pymongo.AsyncMongoClient`.
    """
    options: dict[str, Any] = {
        "uuidRepresentation": "standard",
        "tz_aware": True,
        "serverSelectionTimeoutMS": int(config["timeout"] * 1000),
    }
    options.update(effective.config_database_credentials(dict(config)))
    return options


_repository: ConfigRepository | None = None  # pylint: disable=invalid-name
_repository_lock = threading.Lock()


def get_repository() -> ConfigRepository:
    """
    Return the repository of the database configured by the effective settings, see
    :func:`service.effective.config_database_settings`.

    The instance, and with it the connection pool of the client, is created once and then shared. After the settings
    have been changed, :func:`reset_repository` makes the next call connect with the new settings. The client reports
    whether the database is online to :mod:`configdb.status`.

    Returns
    -------
    ConfigRepository
        The shared repository.

    Raises
    ------
    DatabaseUnavailable
        If the client cannot be created, e.g. the host is not a valid MongoDB URI. The reason is reported as the
        status of the database, too.
    """
    global _repository  # pylint: disable=global-statement
    with _repository_lock:
        if _repository is None:
            config = effective.config_database_settings()
            monitor = status.new_monitor()
            try:
                client: pymongo.MongoClient[Any] = pymongo.MongoClient(
                    config["host"], event_listeners=[monitor], **client_options(config)
                )
            except (pymongo.errors.PyMongoError, ValueError, OSError) as exc:
                # The driver refuses some hosts with other errors than its own: a ValueError for a port that is no
                # port, an OSError for a certificate file that cannot be read. It may echo parts of the URI.
                reason = mongo_uri.redact(str(exc))
                status.report_error(monitor, reason)
                raise DatabaseUnavailable(reason) from exc
            database = config["database"]
            monitor.set_check(lambda: write_problem(client, database))
            _repository = ConfigRepository(client, config["database"])
        return _repository


def reset_repository() -> None:
    """Close the client of the shared repository and forget it. The next call of :func:`get_repository` reconnects."""
    global _repository  # pylint: disable=global-statement
    with _repository_lock:
        if _repository is not None:
            _repository.client.close()
        _repository = None


def ensure_repository() -> None:
    """
    Create the client of the shared repository, which reports the status of the configuration database (see
    :mod:`configdb.status`), if it does not exist yet. A client that cannot be created (e.g. an invalid host) is
    reported as the status as well, not raised, and the next call of :func:`get_repository` tries again.
    """
    try:
        get_repository()
    except DatabaseUnavailable:
        pass  # Reported as the status


def reconnect_repository() -> None:
    """
    Close the client of the shared repository and connect with the current settings, see :func:`ensure_repository`.
    """
    reset_repository()
    ensure_repository()
