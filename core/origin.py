"""
The origin check of the WebSocket connections, as an ASGI middleware.

A browser sends the session cookie with the handshake of a WebSocket to the web interface from any page of the same
site, and that is more than the same origin: another web application on another port of the host, or on another
subdomain if ``ALLOWED_HOSTS`` allows them all (``.example.com``). ``AllowedHostsOriginValidator`` of Channels only
compares the host name of the ``Origin`` header with ``ALLOWED_HOSTS``, so such a page could open the WebSocket as the
signed-in user and read the live state.

:class:`SameOriginValidator` checks the origin like Django checks it for the requests that change something
(``CsrfViewMiddleware``): the handshake must come from a page of the web interface itself, i.e. the host and port of
its ``Origin`` header are those of its ``Host`` header, which must be one of the ``ALLOWED_HOSTS``, or the origin is
one of the ``CSRF_TRUSTED_ORIGINS`` (needed behind a reverse proxy that changes the host). The scheme is not compared:
behind a proxy that terminates TLS, the server may not know it.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from channels.security.websocket import WebsocketDenier
from django.conf import settings
from django.http.request import split_domain_port, validate_host
from django.utils.http import is_same_domain

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[Mapping[str, Any]]]
Send = Callable[[Mapping[str, Any]], Awaitable[None]]
# The wrapped application may type its arguments more narrowly
WrappedApplication = Callable[..., Awaitable[None]]

# The hosts Django allows in debug mode if ALLOWED_HOSTS is empty (django.http.request.HttpRequest.get_host)
DEBUG_HOSTS = [".localhost", "127.0.0.1", "[::1]"]


def _header(scope: Scope, name: bytes) -> str | None:
    """The value of a header of the handshake, None if it is missing."""
    for header, value in scope.get("headers", ()):
        if header.lower() == name:
            return str(value.decode("latin1"))
    return None


def _trusted(origin: str) -> bool:
    """Whether the origin is one of the ``CSRF_TRUSTED_ORIGINS``, where ``https://*.example.com`` is any subdomain."""
    parsed = urlsplit(origin)
    for trusted in settings.CSRF_TRUSTED_ORIGINS:
        if "*" not in trusted:
            if origin == trusted:
                return True
            continue
        pattern = urlsplit(trusted)
        if parsed.scheme == pattern.scheme and is_same_domain(parsed.netloc, pattern.netloc.lstrip("*")):
            return True
    return False


def is_same_origin(scope: Scope) -> bool:
    """
    Return whether the handshake of a WebSocket connection comes from a page of the web interface, see the module
    docstring.

    Parameters
    ----------
    scope: dict
        The scope of the connection.

    Returns
    -------
    bool
        False without an ``Origin`` header, e.g. for a client that is no browser.
    """
    origin = _header(scope, b"origin")
    if not origin:
        return False
    origin = origin.lower()
    if _trusted(origin):
        return True
    host = (_header(scope, b"host") or "").lower()
    allowed_hosts = settings.ALLOWED_HOSTS or (DEBUG_HOSTS if settings.DEBUG else [])
    return bool(host) and urlsplit(origin).netloc == host and validate_host(split_domain_port(host)[0], allowed_hosts)


class SameOriginValidator:
    """
    Refuse the WebSocket connections that do not come from a page of the web interface (:func:`is_same_origin`) before
    they are accepted. For WebSocket connections only, see ``config/asgi.py``.

    Parameters
    ----------
    app: WrappedApplication
        The application.
    """

    def __init__(self, app: WrappedApplication) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = self.app if is_same_origin(scope) else WebsocketDenier()
        await app(scope, receive, send)
