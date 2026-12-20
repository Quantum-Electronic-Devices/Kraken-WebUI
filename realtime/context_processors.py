"""Template context processors of the realtime app."""

from typing import Any

from django.http import HttpRequest

from configdb import status as config_status
from configdb.repository import ensure_repository
from realtime.mqtt import get_listener_status
from service import datapool
from service.context_processors import password_change


def _hidden(request: HttpRequest) -> bool:
    """
    Whether the site header leaves out the states of the services: for a user who must change the password an admin
    set (see :mod:`service.password_change`). The states are then not even read.
    """
    return password_change(request)["password_change_required"]


def mqtt_status(request: HttpRequest) -> dict[str, Any]:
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
        ``{"mqtt_state": "connected" | "connecting" | "disconnected" | "stopped" | "misconfigured"}``, empty for a user
        who must change the password.
    """
    if _hidden(request):
        return {}
    status = get_listener_status()
    return {"mqtt_state": "connected" if status["connected"] else status["state"]}


def data_db_status(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the state of the sensor data database as ``data_db_state``, why it is disconnected, read-only or limited as
    ``data_db_reason`` and whether it is limited as ``data_db_limited``, so that the site header is rendered with them,
    like :func:`mqtt_status`. Why it is limited is for admins only, see :func:`service.datapool.for_user`.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"data_db_state": "connected" | "connecting" | "read-only" | "disconnected" | "unconfigured",
        "data_db_reason": str or None, "data_db_limited": bool}``, see :mod:`service.datapool`, empty for a user who
        must change the password.
    """
    if _hidden(request):
        return {}
    user = getattr(request, "user", None)  # None without the authentication middleware
    status = datapool.for_user(datapool.get_status(), user is not None and user.is_superuser)
    return {
        "data_db_state": status["state"],
        "data_db_reason": status["reason"],
        "data_db_limited": status["limited"],
    }


def config_db_status(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the state of the configuration database as ``config_db_state`` and why it is disconnected or read-only as
    ``config_db_reason``, so that the site header is rendered with them, like :func:`mqtt_status`. Creates the client
    of the shared repository, which reports the state, if no request has done so yet.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"config_db_state": "connected" | "connecting" | "read-only" | "disconnected", "config_db_reason": str or
        None}``, see :mod:`configdb.status`, empty for a user who must change the password.
    """
    if _hidden(request):
        return {}
    ensure_repository()
    status = config_status.get_status()
    return {"config_db_state": status["state"], "config_db_reason": status["reason"]}
