"""Template context processors of the realtime app."""

from typing import Any

from django.http import HttpRequest

from realtime.mqtt import get_listener_status


def mqtt_status(request: HttpRequest) -> dict[str, Any]:  # pylint: disable=unused-argument
    """
    Expose the state of the MQTT listener as ``mqtt_state``, so that the site header is rendered with it.

    Without it, the header would show a placeholder until the WebSocket of the page reports the state, i.e. on every
    page change. The header keeps updating it from the WebSocket (static/js/pages/header.js).

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"mqtt_state": "connected" | "connecting" | "disconnected" | "stopped" | "misconfigured"}``.
    """
    status = get_listener_status()
    return {"mqtt_state": "connected" if status["connected"] else status["state"]}
