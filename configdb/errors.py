"""
The errors raised by the repository of the sensor configuration database (:mod:`configdb.repository`), and the
conversion of the errors of pymongo and pydantic into them.
"""

import re
from typing import Any

import pymongo.errors
from pydantic import ValidationError
from pydantic_core import to_jsonable_python

from service.mongo_errors import error_message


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
        return DatabaseUnavailable(error_message(exc))
    details = exc.details or {}
    # "... to execute command { insert: "Host", ordered: true, lsid: ... }" -> "... to execute command insert"
    reason = COMMAND_DUMP.sub(r"command \1", error_message(exc))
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
        The fields of the unique index, e.g. ``("hostname", "port")`` or ``("channels.topic",)``. The message names
        them by their own name, e.g. "topic".
    among: str, default=""
        The human readable name of the documents among which the fields are unique (see
        :meth:`configdb.schema.CollectionSpec.unique_among`), empty if they are unique among all documents.
    value: Any, default=None
        The value that another document has as well, if the index has one field and the value is known.
    location: list or None, default=None
        Where the value is in the document, like the location of a validation error, e.g. ``["channels", 1, "topic"]``.
    """

    def __init__(
        self, fields: tuple[str, ...], among: str = "", *, value: Any = None, location: list[str | int] | None = None
    ) -> None:
        names = ", ".join(name.rsplit(".", 1)[-1] for name in fields)
        if location is not None:
            names += f" {value!r}" if isinstance(value, str) else f" {value}"
        if among:
            message = f"Another of the {among} has the same {names}."
        else:
            message = f"A document with the same {names} already exists."
        super().__init__(message)
        self.fields = fields
        self.among = among
        self.value = value
        self.location = location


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


def duplicate_label_error(loc: list[str | int], used_by: str, label: str) -> dict[str, Any]:
    """
    Return the validation error of a channel that would store its data with the database label of another channel
    that does so, for :class:`ValidationFailed`.

    Parameters
    ----------
    loc: list[str | int]
        The path of the label in the document, e.g. ``["channels", 1, "database", "label"]``.
    used_by: str
        The channel that has the label, for the message.
    label: str
        The refused label.

    Returns
    -------
    dict
        The error with the keys ``type`` (``duplicate_label``), ``loc``, ``msg`` and ``input``.
    """
    return {
        "type": "duplicate_label",
        "loc": loc,
        "msg": f"The database label is already used by {used_by}.",
        "input": label,
    }
