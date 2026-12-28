"""
Access to the sensor configuration database (MongoDB) of the Kraken sensor daemon.

All documents are validated with the models in :mod:`configdb.schema` before they are written. The documents returned
are JSON-safe dicts: the MongoDB ``_id`` is returned as ``"id"``, UUIDs as strings and datetimes in ISO 8601 format.
Documents in the database that do not validate are still returned, but carry the validation errors in the key
``"_invalid"``.

The sensors of all types share the collection ``Sensor`` with the daemon and other programs. A slug of the sensors only
reads and writes the documents of its ``type`` (see :attr:`configdb.schema.CollectionSpec.filter`). A document is
updated with ``$set`` of the fields that changed, never replaced, so that the fields of the other programs survive:
unknown fields of a sensor, and unknown fields of a channel that keeps its sid. Any other unknown field is refused
(:class:`ValidationFailed`): it is a typo, that would be lost without a message.

Every document returned carries its revision in the key ``"_revision"``, a hash of the document as stored (see
:func:`compute_revision`). Updates and deletions can be made conditional on the revision (optimistic locking): they
fail with :class:`RevisionMismatch` if the document was changed in the meantime. The users who write documents are
remembered and the writes are published to the change hub, see :mod:`configdb.changes`.

The ``database`` sections of the channels of the sensors are the rows of the channels in the sensor data database, see
:mod:`configdb.datadb`. They are read with a sensor. A sensor is saved in the transaction that writes its rows: a
sensor whose channel would store its data with the label of another channel that does so is not saved
(:class:`ValidationFailed`), and the rows are rolled back if the sensor cannot be saved. The sensors returned
by :meth:`ConfigRepository.get`, :meth:`ConfigRepository.create` and :meth:`ConfigRepository.update` carry the key
``"_data_db"``: ``{"available": bool, "configured": bool, "reason": str or None}``. If the sensor data database is not
available, the sections are left out and the rows are not changed; the configuration is saved all the same. While it is
available, ``"_data_db"`` also has the ``"revision"`` of the rows and the user who wrote them with the web interface
(``"changed_by"``, None if unknown).

UUIDs are stored as BSON binary subtype 4, like the daemon does with ``uuidRepresentation="standard"``. They are
converted explicitly, so that the repository works independent of the UUID representation configured for the client.
"""

import copy
import hashlib
import json
import logging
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

from service import effective
from service.connection import missing_actions
from service.mongo_errors import error_message

from . import status
from .changes import ROWS, lookup_writer, publish_local_change, remember_writer, restore_writer, writer_label
from .datadb import (
    ChannelState,
    DataDatabase,
    DataDatabaseError,
    DataDatabaseNotConfigured,
    DuplicateLabel,
    duplicate_labels,
    has_channels,
    insert_states,
    requested_states,
    rows_revision,
)
from .errors import (  # pylint: disable=unused-import  # RepositoryError: from configdb.repository import <name>
    DatabaseRefused,
    DatabaseUnavailable,
    DocumentNotFound,
    DuplicateKey,
    RepositoryError,
    RevisionMismatch,
    UnknownCollection,
    ValidationFailed,
    database_error,
    duplicate_label_error,
    json_safe_errors,
)
from .schema import COLLECTIONS, CollectionSpec, DeviceDocument, UniqueIndex

# Fields set by the server. They are ignored in the data passed to create and update.
SERVER_FIELDS = ("id", "date_created", "date_modified", "_revision", "_data_db", "_invalid")
# The number of hex digits of a revision.
REVISION_LENGTH = 16

logger = logging.getLogger(__name__)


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

    The revision is the start of the SHA-256 hash of the canonical JSON of the document: normalised with
    :func:`from_bson`, so that it does not depend on the UUID and timezone options of the client, and serialised with
    sorted keys. It is the same for a document read with ``find()``, received from a change stream or just written,
    in every process, and changes with any change of the stored document, also one made outside the web interface
    that does not touch ``date_modified``.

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

    The compare-and-swap of conditional writes: ``update_one`` and ``delete_one`` with this filter change the
    document only if it is still the one the revision was checked against, atomically on the server.

    The filter compares the whole document (``$$ROOT``): a filter on every top-level field would miss added fields
    and match arrays by their elements, and a version field would be updated neither by the daemon nor by mongosh.
    ``$literal`` keeps strings that start with ``$`` from being taken as field paths, the ``_id`` lets the server use
    the index. Numbers of different BSON types but the same value (``1`` and ``1.0``) compare equal, so such a change
    between the read and the write goes unnoticed.

    Parameters
    ----------
    raw: Mapping
        The document as read from the database with the same client.
    """
    return {"_id": raw["_id"], "$expr": {"$eq": ["$$ROOT", {"$literal": dict(raw)}]}}


def field_values(document: Mapping[str, Any], path: str) -> list[Any]:
    """
    Return the values of a (dotted) field path of a stored document, like MongoDB indexes them: the path
    ``channels.topic`` gives the topic of every channel. Empty if the document does not have the field.
    """
    values: list[Any] = [document]
    for key in path.split("."):
        items = [item for value in values for item in (value if isinstance(value, list) else [value])]
        values = [item[key] for item in items if isinstance(item, Mapping) and key in item]
    return values


def in_scope(document: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    """
    Tell whether a document matches the filter (``partialFilterExpression``) of a partial index: plain field values and
    ``{"$exists": bool}`` or ``{"$type": "string"}``. With any other operator the answer is False: the index is then
    left to the database.
    """
    for path, condition in scope.items():
        values = field_values(document, path)
        if not isinstance(condition, Mapping):
            matches = condition in values
        elif condition == {"$type": "string"}:
            matches = any(isinstance(value, str) for value in values)
        else:
            matches = set(condition) == {"$exists"} and bool(values) == condition["$exists"]
        if not matches:
            return False
    return True


def value_location(document: Mapping[str, Any], path: str, value: Any) -> list[str | int]:
    """
    Return where a value of a field path is in a document, like the location of a validation error: ``["uid"]``, or
    ``["channels", 1, "topic"]`` for the topic of the second channel.
    """
    head, _, rest = path.partition(".")
    items = document.get(head)
    if rest and isinstance(items, list):
        for index, item in enumerate(items):
            if isinstance(item, Mapping) and item.get(rest) == value:
                return [head, index, rest]
    return [head]


def same_value(stored: Any, value: Any) -> bool:
    """
    Tell whether a stored value is the value to be written. Other than ``==``, a boolean is no number and a float no
    integer: ``True``, ``1`` and ``1.0`` differ, also in lists and dicts, e.g. as the argument of a function call.
    """
    if isinstance(stored, Mapping) and isinstance(value, Mapping):
        return stored.keys() == value.keys() and all(same_value(stored[key], value[key]) for key in stored)
    if isinstance(stored, list) and isinstance(value, list):
        return len(stored) == len(value) and all(map(same_value, stored, value))
    if isinstance(stored, (bool, float)) or isinstance(value, (bool, float)):
        return type(stored) is type(value) and stored == value
    return bool(stored == value)


def field_paths(value: Any, path: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """
    Return the paths of all fields of a document. The entries of a list share a path, e.g. ``("channels", "sid")``: they
    may have been moved.
    """
    if isinstance(value, Mapping):
        return {(*path, key) for key in value}.union(*(field_paths(item, (*path, key)) for key, item in value.items()))
    if isinstance(value, list):
        return set().union(*(field_paths(item, path) for item in value))
    return set()


def keep_foreign_channel_fields(document: dict[str, Any], stored: Mapping[str, Any]) -> None:
    """
    Copy the fields of the stored channels, that the models do not know, to the channels with the same sid of a
    document to be written: the settings of other programs, which share the document.
    """
    stored_channels = stored.get("channels")
    if not isinstance(stored_channels, list) or not isinstance(document.get("channels"), list):
        return
    by_sid = {channel.get("sid"): channel for channel in stored_channels if isinstance(channel, Mapping)}
    document["channels"] = [dict(by_sid.get(channel["sid"], {})) | channel for channel in document["channels"]]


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
            return ConfigRepository._without_rows(document, exc)
        insert_states(document, states)
        revision = rows_revision(states)
        writer = writer_label(lookup_writer(ROWS, str(document["id"]), revision))
        document["_data_db"] = {"available": True, "configured": True, "reason": None}
        document["_data_db"] |= {"revision": revision, "changed_by": writer}
        return document

    @staticmethod
    def _without_rows(document: dict[str, Any], exc: DataDatabaseError) -> dict[str, Any]:
        """Add to a sensor, which has no sections, why its rows were not read or written."""
        logger.warning("The sensor data database is unavailable: %s", exc)
        configured = not isinstance(exc, DataDatabaseNotConfigured)
        document["_data_db"] = {"available": False, "configured": configured, "reason": str(exc)}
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
    def _validate(
        spec: CollectionSpec, data: dict[str, Any], stored: Mapping[str, Any] | None = None
    ) -> DeviceDocument:
        """
        Validate the data of a document to be written. Fields the model does not know are refused, unless the `stored`
        document has them as well: they belong to another program.
        """
        try:
            # By name only: the alias "_id" is a name of the database, not of the API
            return spec.model.model_validate(data, extra="forbid", by_alias=False, by_name=True)
        except ValidationError as exc:
            foreign = field_paths(stored)
            errors = [
                error | {"msg": "Unknown field"} if error["type"] == "extra_forbidden" else error
                for error in json_safe_errors(exc)
                if error["type"] != "extra_forbidden"
                or tuple(part for part in error["loc"] if isinstance(part, str)) not in foreign
            ]
        if errors:
            raise ValidationFailed(errors)
        try:
            return spec.model.model_validate(data)
        except ValidationError as exc:  # e.g. a validator that only runs if the fields are accepted
            raise ValidationFailed(json_safe_errors(exc)) from None

    @staticmethod
    def _duplicate(
        spec: CollectionSpec, index: UniqueIndex, document: Mapping[str, Any], shared: Mapping[str, Any]
    ) -> DuplicateKey:
        """
        Return the error for a document that violates a unique index.

        Parameters
        ----------
        spec: CollectionSpec
            The collection.
        index: UniqueIndex
            The index.
        document: Mapping
            The document that was refused.
        shared: Mapping
            By the fields of the index: the value, that another document has as well, if it is known.
        """
        path = index.fields[0]
        value = shared.get(path)
        if len(index.fields) > 1 or value is None:
            return DuplicateKey(index.fields, spec.unique_among(index))
        location = value_location(from_bson(dict(document)), path, value)
        return DuplicateKey(index.fields, spec.unique_among(index), value=value, location=location)

    def _check_unique(self, spec: CollectionSpec, document: dict[str, Any]) -> None:
        """
        Check the unique indexes of the collection, so that they are enforced even if an index does not exist.

        The fields of a partial index are only unique among the documents that match its filter: a document that does
        not match is not checked, and only the documents that match are compared with.
        """
        for index in spec.unique_indexes:
            scope = index.filter or {}
            values = {name: field_values(document, name) for name in index.fields}
            if not in_scope(document, scope) or not all(values.values()):
                continue
            # The filter may have a condition for a field of the index, so the conditions are not merged
            shares = {name: {"$in": found} for name, found in values.items()}
            query = {"$and": [shares, dict(scope)], "_id": {"$ne": document["_id"]}}
            other = self._collection(spec).find_one(query, projection=list(index.fields))
            if other is not None:
                theirs = from_bson(other)
                shared = {
                    name: next((value for value in from_bson(found) if value in field_values(theirs, name)), None)
                    for name, found in values.items()
                }
                raise self._duplicate(spec, index, document, shared)

    def _refused_duplicate(
        self, spec: CollectionSpec, document: Mapping[str, Any], exc: pymongo.errors.DuplicateKeyError
    ) -> DuplicateKey:
        """
        Return the error for a write that a unique index of the database refused, e.g. because another document was
        written since :meth:`_check_unique`. The server names the index by its fields (``keyPattern``) and the value
        (``keyValue``); without them the error names the index of the top level fields.
        """
        details = exc.details or {}
        fields = tuple(details.get("keyPattern") or ())
        index = next((index for index in spec.unique_indexes if index.fields == fields), spec.form_index)
        if index is None or fields == ("_id",):
            return DuplicateKey(("id",))
        return self._duplicate(spec, index, document, from_bson(details.get("keyValue") or {}))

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

    def _write(  # pylint: disable=too-many-arguments
        self,
        spec: CollectionSpec,
        model: DeviceDocument,
        user: str | None,
        stored: dict[str, Any] | None = None,
        *,
        conditional: bool = False,
    ) -> dict[str, Any]:
        """
        Insert or update a validated document, in the transaction that writes the rows of its channels in the sensor
        data database, see :mod:`configdb.datadb`.

        Parameters
        ----------
        spec: CollectionSpec
            The collection.
        model: DeviceDocument
            The validated document.
        user: str or None
            The id of the user who writes the document.
        stored: dict or None, default=None
            None to insert the document. Otherwise the stored document, as read: the fields that differ are set, the
            fields the model does not know are kept.
        conditional: bool, default=False
            If True, the document is only updated if it still is `stored`, see :func:`version_filter`. If nothing
            matches, :class:`DocumentNotFound` or :class:`RevisionMismatch` is raised, depending on whether the
            document still exists.
        """
        document = model.model_dump(mode="python")
        document["_id"] = document.pop("id")
        document = to_bson(document) | dict(spec.filter)
        changes = document
        if stored is not None:
            keep_foreign_channel_fields(document, stored)
            changes = {
                key: value
                for key, value in document.items()
                if key != "_id" and (key not in stored or not same_value(from_bson(stored[key]), from_bson(value)))
            }
            document = stored | changes
        try:
            bson.encode(changes)
        except (bson.errors.BSONError, OverflowError) as exc:
            # A value that BSON cannot hold, e.g. an integer of more than 8 bytes: the driver would refuse it with
            # an error that is none of the database
            message = f"The database cannot store the document: {exc}."
            raise ValidationFailed([{"type": "value_error", "loc": [], "msg": message, "input": None}]) from None
        result = self._read(spec, document)

        def save() -> None:
            # Remember the writer before writing: the change stream event can arrive before this method returns.
            remember_writer(spec.slug, result["id"], result["_revision"], user)
            try:
                self._check_unique(spec, document)
                if stored is not None:
                    query = version_filter(stored) if conditional else {"_id": stored["_id"]}
                    if self._collection(spec).update_one(query, {"$set": changes}).matched_count == 0:
                        raise self._conflict(spec, model.id)
                else:
                    if spec.id_from_device and self._collection(spec).find_one({"_id": document["_id"]}, ["_id"]):
                        raise DuplicateKey(("id",))  # a config of this device exists already
                    self._collection(spec).insert_one(document)
            except pymongo.errors.DuplicateKeyError as exc:
                raise self._refused_duplicate(spec, document, exc) from None
            except pymongo.errors.PyMongoError as exc:
                raise database_error(exc, self.database_name) from exc
            publish_local_change("insert" if stored is None else "update", spec.slug, result["id"], result)

        return self._save_with_rows(spec, model, result, save, user)

    def _save_with_rows(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        spec: CollectionSpec,
        model: DeviceDocument,
        result: dict[str, Any],
        save: Callable[[], None],
        user: str | None,
    ) -> dict[str, Any]:
        """
        Run ``save``, which writes the configuration ``result`` of ``model``, in the transaction that writes the rows
        of its channels, and return the document with its sections. Without the sensor data database, the
        configuration is saved without its rows. ``user`` is remembered as the writer of the rows if they change.

        Raises
        ------
        ValidationFailed
            If a channel would store its data with the label of another channel that does so. Nothing is saved.
        """
        if not has_channels(spec.model):
            save()
            return result
        states = requested_states(model)
        conflicts: Mapping[int, tuple[UUID, int] | None] = {
            sid: (model.id, other) for sid, other in duplicate_labels(states).items()
        }
        if conflicts:
            raise self._duplicate_labels(spec, model, states, conflicts)
        saved = False
        try:
            with self.data_database.writing(model.id, states) as (rows, changed):
                if changed:
                    # Before the commit: its notification can arrive before this method returns
                    remember_writer(ROWS, str(model.id), rows_revision(rows), user)
                save()
                saved = True
        except DuplicateLabel as exc:
            raise self._duplicate_labels(spec, model, states, exc.conflicts) from None
        except DataDatabaseError as exc:
            # Unavailable: the sensor is saved without its rows. Not undone: a commit that fails after the save.
            if not saved:
                save()
            return self._without_rows(copy.deepcopy(result), exc)
        return self._with_rows(spec, result, lambda: rows)

    def _duplicate_labels(
        self,
        spec: CollectionSpec,
        model: DeviceDocument,
        states: Mapping[int, ChannelState | None],
        conflicts: Mapping[int, tuple[UUID, int] | None],
    ) -> ValidationFailed:
        """
        Return the error of a sensor whose channels would store their data with the label of another channel that
        does so: an error at the label of each such channel that names the channel that has the label.

        Parameters
        ----------
        conflicts: Mapping
            By the sid of each refused channel: the uuid and the sid of the channel that has its label, if known.
        """
        sids = [channel.sid for channel in getattr(model, "channels")]
        errors = []
        for sid, used in conflicts.items():
            if used is None:
                used_by = "another channel"
            elif used[0] == model.id:
                used_by = f"channel {used[1]} of this sensor"
            else:
                used_by = self._describe_channel(spec, *used)
            label = states[sid].label  # type: ignore[union-attr]  # Only channels with a section conflict
            errors.append(duplicate_label_error(["channels", sids.index(sid), "database", "label"], used_by, label))
        return ValidationFailed(errors)

    def _describe_channel(self, spec: CollectionSpec, uuid: UUID, sid: int) -> str:
        """
        Return a channel of another sensor for a message, e.g. 'channel 1 of the Tinkerforge sensor "Bricklet"'.
        `spec` is any spec of the sensors: they share their collection, the type of the document tells its kind.
        """
        try:
            raw = self._collection(spec).find_one({"_id": Binary.from_uuid(uuid)}, ["label", "type"])
        except pymongo.errors.PyMongoError as exc:
            raise database_error(exc, self.database_name) from exc
        if raw is None:
            return f"channel {sid} of a sensor that is not in the configuration ({uuid})"
        sensors = (other for other in COLLECTIONS.values() if has_channels(other.model))
        item = next((other.item for other in sensors if in_scope(raw, other.filter)), "sensor")
        return f'channel {sid} of the {item} "{raw.get("label") or uuid}"'

    def _find_raw(self, spec: CollectionSpec, doc_id: UUID) -> dict[str, Any]:
        try:
            raw = self._collection(spec).find_one({"_id": Binary.from_uuid(doc_id)} | dict(spec.filter))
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
            documents = list(self._collection(spec).find(dict(spec.filter)))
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
            The fields of the document. The :data:`SERVER_FIELDS` are ignored, except for the ``id`` if the collection
            takes it from the device. Other unknown fields are refused.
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
        Validate and update a document: the fields that changed are set (``$set``), the fields that are not part of the
        schema are kept. The creation date is kept, the modification date is set to now.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: UUID or str
            The id of the document.
        data: dict
            The fields of the document. The :data:`SERVER_FIELDS` are ignored. Unknown fields are refused, unless the
            stored document has them.
        partial: bool
            If True, only the (top level) fields given in ``data`` are changed, otherwise ``data`` replaces the
            fields of the schema: those it does not give get their default.
        revision: str or None, default=None
            The revision the caller based the change on (quotes are stripped). If given, the document is only
            updated if it still has this revision; the check and the update are atomic, see
            :func:`version_filter`. If None, the document is updated unconditionally.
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
        # Without a revision, the document is updated whatever happened since it was read above.
        return self._write(spec, self._validate(spec, data, existing), user, raw, conditional=revision is not None)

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
                reason = error_message(exc)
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
