"""
What the pages need to know of the sub-path the web interface is served from: ``{% prefixed %}``, a path that has no
named URL, e.g. the WebSocket, below the sub-path, and ``{% csrf_cookie %}``, the name of the CSRF cookie.
"""

from django import template
from django.conf import settings
from django.urls import get_script_prefix

register = template.Library()


@register.simple_tag
def prefixed(path: str) -> str:
    """
    Return ``path`` below the sub-path the web interface is served from (``KRAKEN_URL_PREFIX``), like ``{% url %}``.

    Parameters
    ----------
    path: str
        The path without the sub-path, e.g. ``ws/live/``.

    Returns
    -------
    str
        e.g. ``/kraken/ws/live/``, or ``/ws/live/`` without a sub-path.
    """
    return get_script_prefix() + path.lstrip("/")


@register.simple_tag
def csrf_cookie() -> str:
    """Return the name of the CSRF cookie for the scripts of the page, see :func:`core.urlprefix.cookie_prefix`."""
    name: str = settings.CSRF_COOKIE_NAME
    return name
