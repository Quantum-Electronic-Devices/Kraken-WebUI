"""
The JSON API of the configuration database.

``GET schema/``
    All collections with their label, description, form descriptors (see :mod:`configdb.schema_ui`), JSON schema and
    the channels of their device types (see :mod:`configdb.device_types`, null for collections without device types).
``GET <slug>/``, ``POST <slug>/``
    List all documents of a collection or create a new one (``201``). The sensors of each type have their own slug;
    their ``type`` is set by the server.
``GET|PUT|PATCH|DELETE <slug>/<uuid>/``
    Read, replace, partially update or delete (``204``) a document.

Every document carries its revision in the key ``"_revision"`` (see :func:`configdb.repository.compute_revision`).
``_revision``, like ``id``, ``date_created`` and ``date_modified``, is ignored in request bodies. Other fields the
model does not know are refused, unless the stored document has them. The responses with a single document (``GET``,
``PUT``, ``PATCH`` and ``POST``) set the header ``ETag: "<revision>"``.

``POST stored-data/`` with ``{"ids": ["<uuid>", ...]}``
    Whether the sensor data database has stored data of each of the sensors, for editors and admins only, see
    :func:`stored_data`.

``PUT``, ``PATCH`` and ``DELETE`` require the header ``If-Match: "<revision>"`` (the quotes are optional, a weak
``W/"<revision>"`` counts like the strong one) with the revision the change is based on. The document is only changed if
it still has this revision; the check and the write are atomic. Without the header the response is ``428``. If the
document was changed in the meantime, the response is ``412`` with the current document and the username of the user
who changed it (``null`` if unknown, e.g. a change with mongosh; ``"a deleted user"`` if the user was deleted since)::

    {"error": "The document was changed by someone else.",
     "details": {"document": {..., "_revision": "..."}, "changed_by": "alice"}}

Errors: ``404`` unknown collection or document, ``422`` validation failed (``details`` holds the pydantic errors),
``409`` duplicate unique key (``details`` names the ``fields`` of the unique index, e.g. ``["channels.topic"]``, the
documents ``among`` which they are unique, if not all, and the location ``loc`` of the value in the document, if known),
``428`` missing ``If-Match``, ``412`` revision mismatch, ``503`` configuration database unavailable, ``502``
configuration database refused the request (e.g. the user may not write; admins are told why), ``405`` method not
allowed.

The sensors returned by ``GET <slug>/<uuid>/``, ``PUT``, ``PATCH`` and ``POST`` carry the ``database`` section of each
channel, its row in the sensor data database, and ``"_data_db"``: whether that database was available (the ``reason``
why not is null for users who are no admins). If it is not, the sections are left out and a save does not change the
rows, see :mod:`configdb.repository`. Otherwise ``"_data_db"`` has the ``revision`` of the rows. A request that sends it
back (``{"_data_db": {"revision": "..."}, "channels": [...]}``) with a ``database`` section gets a ``412`` if the rows
were changed in the meantime, without the sensor, with the current ones in the document. ``changed_by`` is null if they
were not changed with the web interface.

A database label is unique among the channels that store their data. A sensor with a label that another such channel
has is not saved: ``422`` with an error of the type ``duplicate_label`` at the label, e.g. at
``["channels", 1, "database", "label"]``, which names the channel that has it.
"""

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.http import HttpRequest, HttpResponse, JsonResponse

from core.api import (
    api_login_required,
    error_response,
    json_body,
    parse_json_body,
    staff_required_for_writes,
)
from core.dbstate import UNAVAILABLE_MESSAGE
from service import mongo_uri

from .datadb import DataDatabaseError
from .device_types import device_types
from .repository import (
    DatabaseRefused,
    DatabaseUnavailable,
    DuplicateKey,
    RepositoryError,
    RevisionMismatch,
    ValidationFailed,
    get_repository,
)
from .schema import COLLECTIONS
from .schema_ui import describe_model

PRECONDITION_REQUIRED_MESSAGE = "If-Match header with the document revision is required."


logger = logging.getLogger(__name__)


def _method_not_allowed(allowed: tuple[str, ...]) -> JsonResponse:
    response = error_response("Method not allowed.", status=405)
    response["Allow"] = ", ".join(allowed)
    return response


def _repository_error_response(exc: RepositoryError, admin: bool) -> JsonResponse:
    """Translate an error of the repository to the matching HTTP response, see :func:`database_error_response`."""
    if isinstance(exc, (DatabaseRefused, DatabaseUnavailable)):
        return database_error_response(exc, admin)
    if isinstance(exc, ValidationFailed):
        return error_response(str(exc), status=422, details=exc.errors)
    if isinstance(exc, DuplicateKey):
        details: dict[str, Any] = {"fields": list(exc.fields)}
        if exc.among:
            details["among"] = exc.among
        if exc.location is not None:
            details["loc"] = exc.location
        return error_response(str(exc), status=409, details=details)
    if isinstance(exc, RevisionMismatch):
        return error_response(str(exc), status=412, details={"document": exc.document, "changed_by": exc.changed_by})
    # UnknownCollection and DocumentNotFound
    return error_response(str(exc), status=404)


def database_error_response(exc: DatabaseRefused | DatabaseUnavailable, admin: bool) -> JsonResponse:
    """
    Translate an error of the configuration database to the matching HTTP response and log it as a warning. Shared
    by the views that read the configuration database, also those of other apps.

    Parameters
    ----------
    exc: DatabaseRefused or DatabaseUnavailable
        The error of the repository.
    admin: bool
        Whether the user is an admin. Only admins get the reason: it names servers, databases and their errors.

    Returns
    -------
    JsonResponse
        ``502`` if the database refused the request, for admins with the reason as the message. ``503`` if it is
        unavailable, for admins with the reason in ``details`` (left out if there is none). The other users get
        :data:`core.dbstate.UNAVAILABLE_MESSAGE` for both. A password in a connection string is never returned.
    """
    if isinstance(exc, DatabaseRefused):
        message = mongo_uri.redact(str(exc))
        logger.warning("%s", message)
        return error_response(message if admin else UNAVAILABLE_MESSAGE, status=502)
    # pymongo may echo parts of the URI: never return a password to the browser.
    details = mongo_uri.redact(str(exc))
    logger.warning("The configuration database is unavailable: %s", details)
    if not admin:
        return error_response(UNAVAILABLE_MESSAGE, status=503)
    return error_response("The configuration database is unavailable.", status=503, details=details or None)


def _document_response(request: HttpRequest, data: dict[str, Any], status: int = 200) -> JsonResponse:
    """
    Return a document with its revision as entity tag. Only admins get why the sensor data database is unavailable
    (the ``reason`` of ``"_data_db"``): it is the error of the driver, which names the server. The other users get a
    ``message`` for it.
    """
    data_db = data.get("_data_db")
    if data_db is not None and not request.user.is_superuser:
        failed = data_db["configured"] and not data_db["available"]
        message = UNAVAILABLE_MESSAGE if failed else None
        data = data | {"_data_db": data_db | {"reason": None, "message": message}}
    response = JsonResponse(data, status=status)
    response["ETag"] = f'"{data["_revision"]}"'
    return response


def _writer(request: HttpRequest) -> str:
    """
    Return the id of the logged-in user, which is remembered as the author of a change. The username is looked up when
    the change is shown, see :func:`configdb.changes.writer_label`.
    """
    return str(request.user.pk)


def _handle(request: HttpRequest, allowed: tuple[str, ...], action: Callable[[], HttpResponse]) -> HttpResponse:
    """Check the method and permissions, then run the action and translate repository errors."""
    if request.method not in allowed:
        return _method_not_allowed(allowed)
    forbidden = staff_required_for_writes(request)
    if forbidden is not None:
        return forbidden
    try:
        return action()
    except ValueError as exc:  # Invalid JSON body
        return error_response(str(exc), status=400)
    except RepositoryError as exc:
        return _repository_error_response(exc, request.user.is_superuser)


@api_login_required
def schema(request: HttpRequest) -> HttpResponse:
    """Describe all collections, including the form descriptors and the JSON schema of their documents."""

    def action() -> HttpResponse:
        collections: list[dict[str, Any]] = [
            {
                "slug": spec.slug,
                "collection": spec.collection,
                "label": spec.label,
                "item": spec.item,
                "description": spec.description,
                # The top level fields, that the form marks as unique. The topics of the channels are unique as well.
                "unique_fields": list(spec.form_index.fields) if spec.form_index else [],
                "unique_among": spec.unique_among(spec.form_index) if spec.form_index else "",
                "id_from_device": spec.id_from_device,
                "form": describe_model(spec.model),
                "json_schema": spec.model.model_json_schema(by_alias=False),
                # The names of the channels (by their sid) by the type of the device of a document
                "device_types": device_types().get(spec.slug),
            }
            for spec in COLLECTIONS.values()
        ]
        return JsonResponse({"collections": collections})

    return _handle(request, ("GET",), action)


@api_login_required
def collection(request: HttpRequest, slug: str) -> HttpResponse:
    """List the documents of a collection (GET) or create a new document (POST)."""

    def action() -> HttpResponse:
        repository = get_repository()
        if request.method == "POST":
            created = repository.create(slug, parse_json_body(request), user=_writer(request))
            return _document_response(request, created, status=201)
        return JsonResponse({"documents": repository.list(slug)})

    return _handle(request, ("GET", "POST"), action)


@api_login_required
def document(request: HttpRequest, slug: str, doc_id: UUID) -> HttpResponse:
    """
    Read (GET), replace (PUT), partially update (PATCH) or delete (DELETE) a document.

    Changes require the ``If-Match`` header with the revision the change is based on, see the module docstring.
    """

    def action() -> HttpResponse:
        repository = get_repository()
        if request.method == "GET":
            return _document_response(request, repository.get(slug, doc_id))
        revision = request.headers.get("If-Match", "").strip()
        if not revision:
            return error_response(PRECONDITION_REQUIRED_MESSAGE, status=428)
        user = _writer(request)
        if request.method == "DELETE":
            repository.delete(slug, doc_id, revision=revision, user=user)
            return HttpResponse(status=204)
        data = parse_json_body(request)
        partial = request.method == "PATCH"
        updated = repository.update(slug, doc_id, data, partial, revision=revision, user=user)
        return _document_response(request, updated)

    return _handle(request, ("GET", "PUT", "PATCH", "DELETE"), action)


@api_login_required
def stored_data(request: HttpRequest) -> HttpResponse:
    """
    Tell whether the sensor data database has stored data of the sensors ``{"ids": ["<uuid>", ...]}`` of the body
    (POST: a host may have more sensors than fit into a URL), for the dialog before a sensor is deleted. For editors
    and admins only, like deleting.

    Returns ``{"stored": {"<uuid>": bool}}``, or ``{"stored": null, "reason": str}`` if it is not known: the sensor
    data database is not configured or unavailable, or its user may not read the table ``sensor_data``. The reason is
    null for editors. ``400`` for a body without a list of uuids.
    """
    if request.method != "POST":
        return _method_not_allowed(("POST",))
    if not request.user.is_staff:
        return error_response("Only editors and admins may ask for the stored data.", status=403)
    return _stored_data(request)


@json_body
def _stored_data(request: HttpRequest, data: dict[str, Any]) -> HttpResponse:
    """Answer :func:`stored_data` for the body ``data``."""
    ids = data.get("ids")
    try:
        if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
            raise ValueError
        uuids = {UUID(value) for value in ids}
    except ValueError:
        return error_response('"ids" must be a list of uuids.', status=400)
    try:
        found = get_repository().data_database.with_data(uuids)
    except DataDatabaseError as exc:
        return JsonResponse({"stored": None, "reason": str(exc) if request.user.is_superuser else None})
    except RepositoryError as exc:
        return _repository_error_response(exc, request.user.is_superuser)
    return JsonResponse({"stored": {str(uuid): uuid in found for uuid in uuids}})
