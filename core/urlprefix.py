"""
Serving the web interface from a sub-path, e.g. ``https://example.com/kraken/``, behind a reverse proxy.

The sub-path comes from ``KRAKEN_URL_PREFIX`` and becomes Django's ``FORCE_SCRIPT_NAME`` (see ``config/settings.py``):
``{% url %}``, ``reverse()``, the redirects and the URLs of the static files start with it.

:class:`UrlPrefixMiddleware` wraps the whole ASGI application, so that the requests and the WebSocket connections
look the same whether the proxy forwards the full path (``/kraken/static/...``) or strips the sub-path first
(``/static/...``, e.g. Traefik's ``StripPrefix``): ``path`` always starts with the sub-path and ``root_path`` is the
sub-path. Django then takes the sub-path off for the URL resolver, and so does the ``URLRouter`` of Channels for the
WebSocket routes. Requests that bypass the proxy, such as the health check of the Docker image (``/health/``), work as
well.

uvicorn's own ``--root-path`` (``UVICORN_ROOT_PATH``) is not needed. It assumes that the proxy has stripped the
sub-path and adds it in front of every path, which gives ``/kraken/kraken/...`` for a proxy that forwards the full
path. A root path set by the server is taken off again here, so setting it does no harm.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, AnyStr

from django.conf import settings
from django.utils.crypto import salted_hmac

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[Mapping[str, Any]]]
Send = Callable[[Mapping[str, Any]], Awaitable[None]]
Application = Callable[[Scope, Receive, Send], Awaitable[None]]
# The wrapped application may type its arguments more narrowly, e.g. Django's ASGIHandler with the TypedDicts of asgiref
WrappedApplication = Callable[..., Awaitable[None]]


def url_prefix(value: str) -> str:
    """
    Normalize ``KRAKEN_URL_PREFIX``: the sub-path with one leading slash and no trailing slash.

    Parameters
    ----------
    value: str
        The raw value, e.g. ``/kraken``, ``kraken/`` or empty.

    Returns
    -------
    str
        e.g. ``/kraken``, or an empty string for no sub-path (empty or ``/``).
    """
    path = value.strip().strip("/")
    return f"/{path}" if path else ""


def cookie_prefix(prefix: str | None, key: str) -> str:
    """
    Return the start of the names of the cookies: ``kraken``, below a sub-path followed by a hash of the sub-path and
    the secret key. Cookies of the whole host, e.g. of another Kraken web interface at its root, are sent below the
    sub-path, too: with the same name, they would take precedence over those of the sub-path.

    Parameters
    ----------
    prefix: str or None
        The sub-path, see :func:`url_prefix`.
    key: str
        The secret key. It cannot be found out from the hash.

    Returns
    -------
    str
        e.g. ``kraken`` or ``kraken_1f3a09bc``.
    """
    if not prefix:
        return "kraken"
    return f"kraken_{salted_hmac('core.urlprefix.cookies', prefix, key, algorithm='sha256').hexdigest()[:8]}"


def _with_prefix(path: AnyStr, server_root: AnyStr, prefix: AnyStr, slash: AnyStr) -> AnyStr:
    """``path`` (``path`` or ``raw_path`` of a scope) without the root path of the server, starting with ``prefix``."""
    if server_root and path.startswith(server_root):
        path = path[len(server_root) :]
    if path == prefix or path.startswith(prefix + slash):
        return path
    return prefix + path


class UrlPrefixMiddleware:  # pylint: disable=too-few-public-methods  # an ASGI application
    """
    Put the sub-path in front of the path of HTTP requests and WebSocket connections that come without it, and set the
    ``root_path`` of their scope to the sub-path. Other scopes (the lifespan) pass unchanged.

    The sub-path is ``FORCE_SCRIPT_NAME`` (from ``KRAKEN_URL_PREFIX``, normalized by :func:`url_prefix`). Without it,
    the scopes pass unchanged.

    Parameters
    ----------
    app: WrappedApplication
        The application.
    """

    def __init__(self, app: WrappedApplication) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        prefix: str | None = settings.FORCE_SCRIPT_NAME
        if prefix and scope["type"] in ("http", "websocket"):
            server_root = scope.get("root_path", "")
            changed: dict[str, Any] = {
                "root_path": prefix,
                "path": _with_prefix(scope["path"], server_root, prefix, "/"),
            }
            raw_path = scope.get("raw_path")
            if raw_path is not None:
                changed["raw_path"] = _with_prefix(raw_path, server_root.encode(), prefix.encode(), b"/")
            scope = {**scope, **changed}
        await self.app(scope, receive, send)
