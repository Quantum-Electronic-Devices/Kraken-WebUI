"""
Access to the sensor configuration database (MongoDB) of the Kraken sensor daemon.

All documents are validated with the models in :mod:`configdb.schema` before they are written. The documents returned
are JSON-safe dicts: the MongoDB ``_id`` is returned as ``"id"``, UUIDs as strings and datetimes in ISO 8601 format.
Documents in the database that do not validate are still returned, but carry the validation errors in the key
``"_invalid"``.

UUIDs are stored as BSON binary subtype 4, like the daemon does with ``uuidRepresentation="standard"``. They are
converted explicitly, so that the repository works independent of the UUID representation configured for the client.
"""

import threading
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pymongo
import pymongo.errors
from bson import Binary
from bson.binary import UUID_SUBTYPE
from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from service import effective

from .schema import COLLECTIONS, CollectionSpec, DeviceDocument

SERVER_FIELDS = ("id", "date_created", "date_modified")


class RepositoryError(Exception):
    """The base class of all errors raised by the repository."""


class UnknownCollection(RepositoryError):
    """There is no collection with the given slug."""


class DocumentNotFound(RepositoryError):
    """There is no document with the given id."""


class DatabaseUnavailable(RepositoryError):
    """The database cannot be reached or returned an error."""


class DuplicateKey(RepositoryError):
    """
    The document violates a unique index of the collection.

    Parameters
    ----------
    fields: tuple[str, ...]
        The fields of the unique index.
    """

    def __init__(self, fields: tuple[str, ...]) -> None:
        super().__init__(f"A document with the same {', '.join(fields)} already exists.")
        self.fields = fields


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


def json_safe_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """
    Convert the errors of a pydantic validation error to JSON-safe dicts.

    Parameters
    ----------
    exc: ValidationError
        The exception raised by pydantic.

    Returns
    -------
    list[dict]
        The errors with the keys ``type``, ``loc``, ``msg``, ``input`` and (optionally) ``ctx``.
    """
    return to_jsonable_python(exc.errors(include_url=False), fallback=str, bytes_mode="base64")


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
    """

    def __init__(self, client: Any, database_name: str) -> None:
        self.client = client
        self.database = client[database_name]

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
            return spec.model.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            result = to_jsonable_python(data, fallback=str, bytes_mode="base64")
            result["_invalid"] = json_safe_errors(exc)
            return result

    @staticmethod
    def _validate(spec: CollectionSpec, data: dict[str, Any]) -> DeviceDocument:
        try:
            return spec.model.model_validate(data)
        except ValidationError as exc:
            raise ValidationFailed(json_safe_errors(exc)) from None

    def _check_unique(self, spec: CollectionSpec, document: dict[str, Any]) -> None:
        """Check the unique index of the collection, so that it is enforced even if the index does not exist."""
        if not spec.unique_fields:
            return
        query = {field: document[field] for field in spec.unique_fields}
        query["_id"] = {"$ne": document["_id"]}
        if self._collection(spec).find_one(query, projection=["_id"]) is not None:
            raise DuplicateKey(spec.unique_fields)

    def _write(self, spec: CollectionSpec, model: DeviceDocument, replace: bool) -> dict[str, Any]:
        """Insert or replace a validated document."""
        document = model.model_dump(mode="python")
        document["_id"] = document.pop("id")
        document = to_bson(document)
        try:
            self._check_unique(spec, document)
            if replace:
                result = self._collection(spec).replace_one({"_id": document["_id"]}, document)
                if result.matched_count == 0:
                    raise DocumentNotFound(f"No document with id {model.id}.")
            else:
                self._collection(spec).insert_one(document)
        except pymongo.errors.DuplicateKeyError:
            raise DuplicateKey(spec.unique_fields) from None
        except pymongo.errors.PyMongoError as exc:
            raise DatabaseUnavailable(str(exc)) from exc
        return self._read(spec, document)

    def _find_raw(self, spec: CollectionSpec, doc_id: UUID) -> dict[str, Any]:
        try:
            raw = self._collection(spec).find_one({"_id": Binary.from_uuid(doc_id)})
        except pymongo.errors.PyMongoError as exc:
            raise DatabaseUnavailable(str(exc)) from exc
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
        """
        spec = self.spec(slug)
        try:
            documents = list(self._collection(spec).find())
        except pymongo.errors.PyMongoError as exc:
            raise DatabaseUnavailable(str(exc)) from exc
        return [self._read(spec, document) for document in documents]

    def get(self, slug: str, doc_id: UUID | str) -> dict[str, Any]:
        """
        Return a single document.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        DatabaseUnavailable
        """
        spec = self.spec(slug)
        return self._read(spec, self._find_raw(spec, _parse_uuid(doc_id)))

    def create(self, slug: str, data: dict[str, Any]) -> dict[str, Any]:
        """
        Validate and insert a new document. The id and the timestamps are created by the server.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        data: dict
            The fields of the document. ``id``, ``date_created`` and ``date_modified`` are ignored.

        Returns
        -------
        dict
            The JSON-safe document as stored.

        Raises
        ------
        UnknownCollection
        ValidationFailed
        DuplicateKey
        DatabaseUnavailable
        """
        spec = self.spec(slug)
        data = {key: value for key, value in data.items() if key not in SERVER_FIELDS}
        # One timestamp for both: the default factories of the model would call now() twice.
        now = datetime.now(UTC)
        data |= {"date_created": now, "date_modified": now}
        return self._write(spec, self._validate(spec, data), replace=False)

    def update(self, slug: str, doc_id: UUID | str, data: dict[str, Any], partial: bool = False) -> dict[str, Any]:
        """
        Validate and replace a document. The creation date is kept, the modification date is set to now.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: UUID or str
            The id of the document.
        data: dict
            The fields of the document. ``id``, ``date_created`` and ``date_modified`` are ignored.
        partial: bool
            If True, only the (top level) fields given in ``data`` are changed, otherwise ``data`` replaces the
            document.

        Returns
        -------
        dict
            The JSON-safe document as stored.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        ValidationFailed
        DuplicateKey
        DatabaseUnavailable
        """
        spec = self.spec(slug)
        uuid = _parse_uuid(doc_id)
        existing = from_bson(self._find_raw(spec, uuid))
        existing.pop("_id")
        data = {key: value for key, value in data.items() if key not in SERVER_FIELDS}
        if partial:
            data = {key: value for key, value in existing.items() if key not in SERVER_FIELDS} | data
        data["id"] = uuid
        if "date_created" in existing:
            data["date_created"] = existing["date_created"]
        data["date_modified"] = datetime.now(UTC)
        return self._write(spec, self._validate(spec, data), replace=True)

    def delete(self, slug: str, doc_id: UUID | str) -> None:
        """
        Delete a document.

        Raises
        ------
        UnknownCollection
        DocumentNotFound
        DatabaseUnavailable
        """
        spec = self.spec(slug)
        uuid = _parse_uuid(doc_id)
        try:
            result = self._collection(spec).delete_one({"_id": Binary.from_uuid(uuid)})
        except pymongo.errors.PyMongoError as exc:
            raise DatabaseUnavailable(str(exc)) from exc
        if result.deleted_count == 0:
            raise DocumentNotFound(f"No document with id {uuid}.")


_repository: ConfigRepository | None = None  # pylint: disable=invalid-name
_repository_lock = threading.Lock()


def get_repository() -> ConfigRepository:
    """
    Return the repository of the database configured by the effective settings, see
    :func:`service.effective.config_database_settings`.

    The instance, and with it the connection pool of the client, is created once and then shared. After the settings
    have been changed, :func:`reset_repository` makes the next call connect with the new settings.

    Returns
    -------
    ConfigRepository
        The shared repository.
    """
    global _repository  # pylint: disable=global-statement
    with _repository_lock:
        if _repository is None:
            config = effective.config_database_settings()
            options: dict[str, Any] = {
                "uuidRepresentation": "standard",
                "tz_aware": True,
                "serverSelectionTimeoutMS": int(config["timeout"] * 1000),
            }
            if config.get("username"):
                options["username"] = config["username"]
            if config.get("password"):
                options["password"] = config["password"]
            _repository = ConfigRepository(pymongo.MongoClient(config["host"], **options), config["database"])
        return _repository


def reset_repository() -> None:
    """Close the client of the shared repository and forget it. The next call of :func:`get_repository` reconnects."""
    global _repository  # pylint: disable=global-statement
    with _repository_lock:
        if _repository is not None:
            _repository.client.close()
        _repository = None
