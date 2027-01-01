"""
A limit for the size of HTTP request bodies, as an ASGI middleware.

Django's ASGI handler reads the whole body of every request into a temporary file before any middleware or view runs,
and spools it to disk above ``FILE_UPLOAD_MAX_MEMORY_SIZE``. ``DATA_UPLOAD_MAX_MEMORY_SIZE`` is only checked later,
when a view reads ``request.body`` or ``request.POST``, and not at all for the file parts of a multipart form. So any
client, signed in or not, could make the server store a body of any size for the duration of the request, and
uvicorn has no limit of its own.

:func:`limit_request_body` answers 413 to a request whose body is larger than ``DATA_UPLOAD_MAX_MEMORY_SIZE``, before
Django reads it: at once if the ``Content-Length`` says so, otherwise (a chunked body) as soon as more bytes arrive.
The views of the application read their data with ``request.body`` or ``request.POST`` and there are no file uploads,
so Django refuses larger bodies anyway, and the limit drops nothing that would have been accepted.

The requests that restore a backup (:data:`RESTORE_PATHS`) carry a backup file, which may be as large as
``RESTORE_MAX_SIZE``. Their views read it with :func:`read_file`. Only an admin may send one: the body of anyone else is
dropped while it arrives, and the view refuses the request as usual (``401`` or ``403``), see :func:`_sent_by_admin`.
A sign-in attempt (:data:`LOGIN_PATH`) may only be as large as ``LOGIN_MAX_SIZE``: anyone can send them, and they wait
in memory (see :mod:`core.login_queue`).
"""

from collections.abc import Awaitable, Callable, Mapping
from importlib import import_module
from typing import Any

from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.auth import get_user
from django.contrib.sessions.backends import signed_cookies
from django.http import HttpRequest, parse_cookie

Scope = dict[str, Any]
Message = Mapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]
# The wrapped application may type its arguments more narrowly, e.g. Django's ASGIHandler with the TypedDicts of asgiref
WrappedApp = Callable[..., Awaitable[None]]

TOO_LARGE_BODY = b"Request body too large."
# The paths, below the sub-path the web interface is served from, of the requests that restore a backup
RESTORE_PATHS = frozenset({"/api/service/backup/config/restore/", "/api/service/backup/sensors/restore/"})
# The path of the sign-in, below the same sub-path
LOGIN_PATH = "/accounts/login/"


def _below_prefix(path: str) -> str:
    """The path of a request without the sub-path the web interface is served from."""
    return path.removeprefix(settings.FORCE_SCRIPT_NAME or "")


def _restores_backup(path: str) -> bool:
    """True for the path of a request that restores a backup."""
    return _below_prefix(path) in RESTORE_PATHS


def body_limit(path: str) -> int | None:
    """
    Return the largest body in bytes of a request to `path` (with the sub-path the web interface is served from), None
    for no limit.
    """
    limit: int | None = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    if limit is not None and _restores_backup(path):
        return max(limit, settings.RESTORE_MAX_SIZE)
    if limit is not None and _below_prefix(path) == LOGIN_PATH:
        return min(limit, settings.LOGIN_MAX_SIZE)
    return limit


def read_file(request: HttpRequest) -> bytes | None:
    """
    Return the body of a request that restores a backup, None if it is larger than :func:`body_limit` allows.
    ``request.body`` would refuse it above ``DATA_UPLOAD_MAX_MEMORY_SIZE``.
    """
    body = request.read()
    limit = body_limit(request.path)
    return None if limit is not None and len(body) > limit else body


def _content_length(scope: Scope) -> int | None:
    """The ``Content-Length`` of the request, or None if it is missing or not a number."""
    for name, value in scope.get("headers", ()):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


@database_sync_to_async
def _sent_by_admin(scope: Scope) -> bool:
    """
    True if the session cookie of the request is that of an active admin. Only used to decide if the body is read: the
    view checks the user again, with the CSRF token.
    """
    cookies = b"; ".join(value for name, value in scope.get("headers", ()) if name.lower() == b"cookie")
    key = parse_cookie(cookies.decode("latin-1")).get(settings.SESSION_COOKIE_NAME)
    if not key:
        return False
    request = HttpRequest()
    # A copy of the session that is not stored: get_user() gives a session signed with an old secret key a new id, which
    # only the response of the view may do, because it also sends the new cookie
    request.session = signed_cookies.SessionStore()
    request.session.update(import_module(settings.SESSION_ENGINE).SessionStore(key).load())
    return bool(get_user(request).is_superuser)


def _without_body(receive: Receive) -> Receive:
    """Return a `receive` that gives the application an empty body and drops the one of the client."""
    answered = False

    async def receive_nothing() -> Message:
        nonlocal answered
        if not answered:
            answered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        while (message := await receive())["type"] != "http.disconnect":
            pass
        return message

    return receive_nothing


async def _send_too_large(send: Send) -> None:
    """Answer 413 Content Too Large."""
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(TOO_LARGE_BODY)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": TOO_LARGE_BODY})


def limit_request_body(app: WrappedApp) -> ASGIApp:
    """
    Wrap an ASGI application so that HTTP request bodies larger than :func:`body_limit` allows are refused with 413.
    Other connections (WebSocket, lifespan) and a limit of None pass through unchanged.
    """

    async def application(scope: Scope, receive: Receive, send: Send) -> None:
        limit = body_limit(scope["path"]) if scope["type"] == "http" else None
        if limit is None:
            await app(scope, receive, send)
            return
        content_length = _content_length(scope)
        if content_length is not None and content_length > limit:
            await _send_too_large(send)
            return
        if _restores_backup(scope["path"]) and not await _sent_by_admin(scope):
            await app(scope, _without_body(receive), send)
            return

        received = 0
        too_large = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Tell the application the client is gone: Django drops the body read so far and sends nothing.
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await app(scope, limited_receive, tracking_send)
        if too_large and not response_started:
            await _send_too_large(send)

    return application
