"""
The current live state as JSON-encodable data: the same documents for the JSON API (:mod:`realtime.views`) and the
WebSocket streams (:mod:`realtime.consumers`).
"""

from collections.abc import Iterable
from typing import Any

from django.contrib.auth import get_user_model

from configdb import status as config_status
from core.sorting import natural_sorted
from realtime.hub import get_hub
from realtime.mqtt import get_listener_status, get_presence
from realtime.presence import LOG_KINDS
from service import datapool, effective
from service.users import last_change as users_last_change
from service.users import user_dict


def status() -> dict[str, Any]:
    """
    Returns
    -------
    dict
        The state of the MQTT listener, see :func:`realtime.mqtt.get_listener_status`, plus the number of ``channels``
        and ``subscribers`` of the hub.
    """
    hub = get_hub()
    return get_listener_status() | {"channels": hub.channel_count, "subscribers": hub.subscriber_count}


def data_db() -> dict[str, Any]:
    """
    Returns
    -------
    dict
        The status of the sensor data database, see :func:`service.datapool.make_status`.
    """
    return datapool.get_status()


def config_db() -> dict[str, Any]:
    """
    Returns
    -------
    dict
        The status of the configuration database, see :func:`configdb.status.make_status`.
    """
    return config_status.get_status()


def settings() -> dict[str, Any]:
    """
    Returns
    -------
    dict
        When and by whom the service settings were last changed, see :func:`service.effective.last_change`.
    """
    return effective.last_change()


def profile(user_pk: Any) -> dict[str, Any]:
    """
    Parameters
    ----------
    user_pk: Any
        The primary key of a user.

    Returns
    -------
    dict
        ``{"username": str, "first_name": str, "last_name": str, "email": str, "email_verified": bool, "role": str}``
        of the user: the username and the role (see :mod:`service.roles`), which the header and the profile page show
        and an admin can change, the fields of the profile page (:class:`web.forms.ProfileForm`) and whether the address
        is confirmed (see :mod:`service.verification`). Empty if there is no such user (anymore).
    """
    user = get_user_model().objects.filter(pk=user_pk).select_related("kraken_profile").first()
    if user is None:
        return {}
    account = user_dict(user)
    return {key: account[key] for key in ("username", "first_name", "last_name", "email", "email_verified", "role")}


def users(user_pk: Any = None) -> dict[str, Any]:  # pylint: disable=unused-argument
    """
    Parameters
    ----------
    user_pk: Any, default=None
        The user of the connection (unused: the list is the same for all admins).

    Returns
    -------
    dict
        ``{"users": [...], "updated_at": str or None, "updated_by": str or None}``: the user accounts in the natural
        order of their usernames (see :func:`core.sorting.natural_sorted`), as ``GET /api/service/users/`` returns them
        (see :func:`service.users.user_dict`), and when and by whom they were last changed (see
        :func:`service.users.last_change`).
    """
    users_and_profiles = get_user_model().objects.select_related("kraken_profile__role_changed_by")
    ordered = natural_sorted(users_and_profiles, key=lambda user: user.get_username())
    accounts = [user_dict(user) for user in ordered]
    return {"users": accounts} | users_last_change()


def channels(topic_filters: Iterable[str] = ()) -> list[dict[str, Any]]:
    """
    Parameters
    ----------
    topic_filters: iterable of str, default=()
        Valid MQTT topic filters. If empty, all channels are returned.

    Returns
    -------
    list of dict
        The known channels with their metadata and latest value, see :meth:`realtime.hub.Channel.as_dict`.
    """
    return [channel.as_dict() for channel in get_hub().channels(topic_filters)]


def devices() -> dict[str, Any]:
    """
    Returns
    -------
    dict
        ``{"nodes": [...], "hosts": [...], "devices": [...]}``, see
        :meth:`realtime.presence.PresenceRegistry.as_dict`. All lists are empty if the listener is not running.
    """
    presence = get_presence()
    return presence.as_dict() if presence is not None else {"nodes": [], "hosts": [], "devices": []}


def node_logs(node_id: str) -> dict[str, Any]:
    """
    Parameters
    ----------
    node_id: str
        The id of a Kraken node (a UUID).

    Returns
    -------
    dict
        ``{"node_id": str, "critical": [...] | None, "error": [...] | None, "warning": [...] | None, "info": [...] |
        None, "debug": [...] | None}``, see :meth:`realtime.presence.PresenceRegistry.logs`. A list is None, if the
        node did not publish it or the listener is not running.
    """
    presence = get_presence()
    logs = presence.logs(node_id) if presence is not None else dict.fromkeys(LOG_KINDS)
    return {"node_id": node_id} | logs
