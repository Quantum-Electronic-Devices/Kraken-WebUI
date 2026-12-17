"""
The JSON API of the configuration database.

``GET schema/``
    All collections with their label, description, form descriptors (see :mod:`configdb.schema_ui`), JSON schema and
    the channels of their device types (see :mod:`configdb.device_types`, null for collections without device types).
``GET stream/``
    The changes of all collections as Server-Sent Events, see :func:`stream`.
``GET <slug>/``, ``POST <slug>/``
    List all documents of a collection or create a new one (``201``).
``GET|PUT|PATCH|DELETE <slug>/<uuid>/``
    Read, replace, partially update or delete (``204``) a document.

Every document carries its revision in the key ``"_revision"`` (see :func:`configdb.repository.compute_revision`).
``_revision``, like ``id``, ``date_created`` and ``date_modified``, is ignored in request bodies. The responses with a
single document (``GET``, ``PUT``, ``PATCH`` and ``POST``) set the header ``ETag: "<revision>"``.

``PUT``, ``PATCH`` and ``DELETE`` require the header ``If-Match: "<revision>"`` (the quotes are optional) with the
revision the change is based on. The document is only changed if it still has this revision; the check and the write
are atomic. Without the header the response is ``428``. If the document was changed in the meantime, the response is
``412`` with the current document and the user who changed it (``null`` if unknown, e.g. a change with mongosh)::

    {"error": "The document was changed by someone else.",
     "details": {"document": {..., "_revision": "..."}, "changed_by": "alice"}}

Errors: ``404`` unknown collection or document, ``422`` validation failed (``details`` holds the pydantic errors),
``409`` duplicate unique key, ``428`` missing ``If-Match``, ``412`` revision mismatch, ``503`` configuration database
unavailable, ``502`` configuration database refused the request (e.g. the user may not write; the message says why),
``405`` method not allowed.

The sensors returned by ``GET <slug>/<uuid>/``, ``PUT``, ``PATCH`` and ``POST`` carry the ``database`` section of each
channel, its row in the sensor data database, and ``"_data_db"``: whether that database was available. If it is not,
the sections are left out and a save does not change the rows, see :mod:`configdb.repository`.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from typing import Any
from uuid import UUID

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.views.decorators.http import require_GET

from core.api import (
    api_login_required,
    async_api_login_required,
    error_response,
    parse_json_body,
    staff_required_for_writes,
)
from core.sse import event_stream_response
from realtime.sessions import StreamSession, watch_session
from service import mongo_uri

from .changes import STATUS, StreamEvent, get_change_hub, status_event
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
from .watcher import ensure_watcher_started

# The maximum time in seconds without any event before a keepalive comment is sent.
KEEPALIVE_INTERVAL = 15.0
# The time in milliseconds the browser waits before reconnecting a lost stream.
RETRY_MILLISECONDS = 5000
# The maximum time in seconds a new stream waits for the first status of a watcher that has just been started.
STATUS_TIMEOUT = 2.0
# The status sent if the watcher has not reported a status yet.
CONNECTING_REASON = "Connecting to the configuration database."
PRECONDITION_REQUIRED_MESSAGE = "If-Match header with the document revision is required."


logger = logging.getLogger(__name__)


def _method_not_allowed(allowed: tuple[str, ...]) -> JsonResponse:
    response = error_response("Method not allowed.", status=405)
    response["Allow"] = ", ".join(allowed)
    return response


def _repository_error_response(exc: RepositoryError) -> JsonResponse:
    """Translate an error of the repository to the matching HTTP response."""
    if isinstance(exc, (DatabaseRefused, DatabaseUnavailable)):
        return _database_error_response(exc)
    if isinstance(exc, ValidationFailed):
        return error_response(str(exc), status=422, details=exc.errors)
    if isinstance(exc, DuplicateKey):
        details: dict[str, Any] = {"fields": list(exc.fields)}
        if exc.among:
            details["among"] = exc.among
        return error_response(str(exc), status=409, details=details)
    if isinstance(exc, RevisionMismatch):
        return error_response(str(exc), status=412, details={"document": exc.document, "changed_by": exc.changed_by})
    # UnknownCollection and DocumentNotFound
    return error_response(str(exc), status=404)


def _database_error_response(exc: DatabaseRefused | DatabaseUnavailable) -> JsonResponse:
    """Translate an error of the configuration database to the matching HTTP response."""
    if isinstance(exc, DatabaseRefused):
        message = mongo_uri.redact(str(exc))
        logger.warning("%s", message)
        return error_response(message, status=502)
    # pymongo may echo parts of the URI: never return a password to the browser.
    details = mongo_uri.redact(str(exc))
    logger.warning("The configuration database is unavailable: %s", details)
    return error_response("The configuration database is unavailable.", status=503, details=details)


def _document_response(data: dict[str, Any], status: int = 200) -> JsonResponse:
    """Return a document with its revision as entity tag."""
    response = JsonResponse(data, status=status)
    response["ETag"] = f'"{data["_revision"]}"'
    return response


def _username(request: HttpRequest) -> str:
    """Return the name of the logged-in user, which is remembered as the author of a change."""
    return request.user.get_username()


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
        return _repository_error_response(exc)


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
                "unique_fields": list(spec.unique_fields),
                "unique_among": spec.unique_among,
                "id_from_device": spec.id_from_device,
                "form": describe_model(spec.model),
                "json_schema": spec.model.model_json_schema(),
                # The names of the channels (the keys of the `config` map) by the type of the device of a document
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
            return _document_response(
                repository.create(slug, parse_json_body(request), user=_username(request)), status=201
            )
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
            return _document_response(repository.get(slug, doc_id))
        revision = request.headers.get("If-Match", "").strip()
        if not revision:
            return error_response(PRECONDITION_REQUIRED_MESSAGE, status=428)
        user = _username(request)
        if request.method == "DELETE":
            repository.delete(slug, doc_id, revision=revision, user=user)
            return HttpResponse(status=204)
        data = parse_json_body(request)
        partial = request.method == "PATCH"
        return _document_response(repository.update(slug, doc_id, data, partial, revision=revision, user=user))

    return _handle(request, ("GET", "PUT", "PATCH", "DELETE"), action)


async def event_stream(session: StreamSession | None = None) -> AsyncGenerator[str]:
    """
    Generate the Server-Sent Events of the change stream, see :func:`stream`.

    The subscription is created when the generator is first iterated and closed when the generator is closed or
    cancelled, i.e. when the client disconnects, or when the session of the request ends.

    Parameters
    ----------
    session: tuple or None, default=None
        The user and the session of the request: the stream ends with the session, see :mod:`realtime.sessions`.

    Yields
    ------
    str
        The ``retry`` field, the events and keepalive comments.
    """
    loop = asyncio.get_running_loop()
    hub = get_change_hub()
    with hub.subscribe() as subscription, watch_session(session, subscription.close):
        yield f"retry: {RETRY_MILLISECONDS}\n\n"
        if hub.status is None:  # The watcher has just been started
            await subscription.wait(STATUS_TIMEOUT)
        last_status: StreamEvent = hub.status or status_event(False, CONNECTING_REASON)
        yield last_status.format()
        last_write = loop.time()
        while not subscription.closed:
            if await subscription.wait(max(0.0, KEEPALIVE_INTERVAL - (loop.time() - last_write))):
                chunks = []
                for event in subscription.drain():
                    if event.name == STATUS:
                        if event == last_status:
                            continue
                        last_status = event
                    chunks.append(event.format())
                if chunks:
                    yield "".join(chunks)
                    last_write = loop.time()
            else:
                yield ": keepalive\n\n"
                last_write = loop.time()


@require_GET
@async_api_login_required
async def stream(request: HttpRequest) -> HttpResponseBase:
    """
    Stream the changes of the configuration database as Server-Sent Events. All logged-in users may read it.

    The stream starts with ``retry: 5000`` and a ``status`` event. The events (see :mod:`configdb.changes`)::

        event: status
        data: {"live": true}

        event: status
        data: {"live": false, "reason": "The configuration database is not a replica set, ..."}

        event: change
        data: {"op": "update", "slug": "hosts", "id": "<uuid>", "document": {..., "_revision": "<revision>"},
               "revision": "<revision>", "user": "alice", "time": "2026-12-04T10:32:07.123Z"}

        event: reset
        data: {}

    ``op`` is ``insert``, ``update`` (also for a replacement) or ``delete``; ``document`` and ``revision`` are ``null``
    for a deletion. ``user`` is the user of the web interface who made the change, ``null`` if unknown. A ``status``
    event is sent again whenever the status changes. ``reset`` means that events may have been missed: the client
    reloads all documents. If there is no event, a ``: keepalive`` comment is sent every ``KEEPALIVE_INTERVAL``
    seconds.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    HttpResponseBase
        The ``text/event-stream`` response.
    """
    ensure_watcher_started()
    session = ((await request.auser()).pk, request.session.session_key)
    return event_stream_response(event_stream(session))
