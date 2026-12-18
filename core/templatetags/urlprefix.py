"""``{% prefixed %}``: a path of the web interface that has no named URL, e.g. the WebSocket, below the sub-path."""

from django import template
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
