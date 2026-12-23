"""Template context processors of the realtime app."""

from typing import Any

from django.http import HttpRequest

from configdb import status as config_status
from configdb.repository import ensure_repository
from realtime import events, snapshots
from realtime.mqtt import get_listener_status
from service import datapool
from service.context_processors import password_change


def _hidden(request: HttpRequest) -> bool:
    """
    Whether the site header leaves out the states of the services: for a user who must change the password an admin
    set (see :mod:`service.password_change`). The states are then not even read.
    """
    return password_change(request)["password_change_required"]


def _for_user(request: HttpRequest, stream: str, status: dict[str, Any]) -> dict[str, Any]:
    """The status as the user may see it, like the one sent to the header later, see :func:`snapshots.for_user`."""
    user = getattr(request, "user", None)  # None without the authentication middleware
    return {"message": None} | snapshots.for_user(stream, status, user is not None and user.is_superuser)


def mqtt_status(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the state of the MQTT listener as ``mqtt_state`` and, for users who are no admins, the text shown while it is
    not connected as ``mqtt_message``, so that the site header is rendered with them.

    Without them, the header would show a placeholder until the WebSocket of the page reports the state, i.e. on every
    page change. The header keeps updating it from the WebSocket (static/js/pages/header.js).

    Returns
    -------
    dict
        ``{"mqtt_state": "connected" | "connecting" | "disconnected" | "stopped" | "misconfigured", "mqtt_message": str
        or None}``, empty for a user who must change the password.
    """
    if _hidden(request):
        return {}
    status = _for_user(request, events.STATUS, get_listener_status())
    return {"mqtt_state": "connected" if status["connected"] else status["state"], "mqtt_message": status["message"]}


def data_db_status(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the state of the sensor data database as ``data_db_state``, whether it is limited as ``data_db_limited``
    and, for admins, why it is disconnected, read-only or limited as ``data_db_reason``. The other users get
    a text for an error as ``data_db_message`` instead. The site header is rendered with them, like in
    :func:`mqtt_status`.

    Returns
    -------
    dict
        ``{"data_db_state": "connected" | "connecting" | "read-only" | "disconnected" | "unconfigured",
        "data_db_reason": str or None, "data_db_message": str or None, "data_db_limited": bool}``, see
        :mod:`service.datapool`, empty for a user who must change the password.
    """
    if _hidden(request):
        return {}
    status = _for_user(request, events.DATA_DB, datapool.get_status())
    return {
        "data_db_state": status["state"],
        "data_db_reason": status["reason"],
        "data_db_message": status["message"],
        "data_db_limited": status["limited"],
    }


def config_db_status(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the state of the configuration database as ``config_db_state`` and, for admins, why it is disconnected or
    read-only as ``config_db_reason``. The other users get a text for an error as ``config_db_message`` instead. The
    site header is rendered with them, like in :func:`mqtt_status`. Creates the client of the shared repository, which
    reports the state, if no request has done so yet.

    Returns
    -------
    dict
        ``{"config_db_state": "connected" | "connecting" | "read-only" | "disconnected", "config_db_reason": str or
        None, "config_db_message": str or None}``, see :mod:`configdb.status`, empty for a user who must change the
        password.
    """
    if _hidden(request):
        return {}
    ensure_repository()
    status = _for_user(request, events.CONFIG_DB, config_status.get_status())
    return {
        "config_db_state": status["state"],
        "config_db_reason": status["reason"],
        "config_db_message": status["message"],
    }
