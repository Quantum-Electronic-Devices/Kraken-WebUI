"""Template context processors of the realtime app."""

from typing import Any

from django.http import HttpRequest

from realtime.mqtt import get_listener_status
from service import datapool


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


def data_db_status(request: HttpRequest) -> dict[str, Any]:  # pylint: disable=unused-argument
    """
    Expose the state of the sensor data database as ``data_db_state``, so that the site header is rendered with it,
    like :func:`mqtt_status`.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"data_db_state": "connected" | "connecting" | "disconnected" | "unconfigured"}``, see
        :mod:`service.datapool`.
    """
    return {"data_db_state": datapool.get_status()["state"]}
