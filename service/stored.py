"""
The values stored on the admin settings page (:class:`service.models.ServiceSettings`) and their last change.

They are cached in the process and replaced when the row is saved (see :mod:`service.signals`). If the database cannot
be read (e.g. before ``migrate``), nothing is cached. On an event loop (the MQTT listener), where the ORM must not be
used, the row is read in a helper thread.
"""

import asyncio
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections

from service.settings_fields import FIELDS

if TYPE_CHECKING:
    from service.models import AccountsChange, ServiceSettings

logger = logging.getLogger(__name__)

# The stored values and the last change, see :func:`ui_values` and :func:`last_change`
_cache: tuple[dict[str, Any], dict[str, Any]] | None = None  # pylint: disable=invalid-name
_cache_lock = threading.Lock()


def values_of(instance: "ServiceSettings") -> dict[str, Any]:
    """
    Return the names and values of the fields set on the settings page: those of `instance` that are not None.
    """
    values = {spec.name: getattr(instance, spec.name) for spec in FIELDS}
    return {name: value for name, value in values.items() if value is not None}


def change_of(instance: "ServiceSettings | AccountsChange | None") -> dict[str, Any]:
    """
    Return when and by whom the settings were last changed on the settings page, or the user accounts (see
    :func:`service.users.last_change`).

    Parameters
    ----------
    instance: ServiceSettings, AccountsChange or None
        The stored settings or the stored change of the user accounts, None if nothing was stored yet.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``, the time in ISO 8601 format.
    """
    updated_at = instance.updated_at if instance is not None else None
    updated_by = instance.updated_by if instance is not None else None
    return {
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
        "updated_by": updated_by.get_username() if updated_by is not None else None,
    }


def _query() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """
    Read the stored values and the last change from the database. None if the database cannot be read (e.g. before
    ``migrate``).
    """
    from service.models import ServiceSettings  # pylint: disable=import-outside-toplevel

    try:
        instance = ServiceSettings.objects.filter(pk=1).select_related("updated_by").first()
    except DatabaseError as exc:
        logger.debug("Cannot read the service settings, using the environment and defaults: %s", exc)
        return None
    return ({} if instance is None else values_of(instance)), _cached_change(instance)


def _cached_change(instance: "ServiceSettings | None") -> dict[str, Any]:
    """
    The last change as it is cached: ``{"updated_at": str or None, "updated_by": the id of the user or None}``. The
    user is kept by its id, not its name, so that :func:`last_change` shows the current name of a user renamed since.
    """
    updated_at = instance.updated_at if instance is not None else None
    return {
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
        "updated_by": instance.updated_by_id if instance is not None else None,
    }


def _username_of(user_id: Any) -> str | None:
    """The current username of the user with the id ``user_id``, None if there is no such user (anymore)."""
    return get_user_model().objects.filter(pk=user_id).values_list("username", flat=True).first()


def _off_loop[T](read: Callable[[], T]) -> T:
    """
    Run a function that uses the ORM: directly, or in a helper thread if called from an event loop, where the ORM must
    not be used. The database connection of the helper thread is closed afterwards.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return read()

    def in_thread() -> T:
        try:
            return read()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="service-settings") as executor:
        return executor.submit(in_thread).result()


def _current_username(user_id: Any) -> str | None:
    """:func:`_username_of`, None if there is no user id or the name cannot be read. See :func:`_off_loop`."""
    if user_id is None:
        return None
    try:
        return _off_loop(lambda: _username_of(user_id))
    except DatabaseError as exc:
        logger.debug("Cannot read the user who last changed the settings: %s", exc)
        return None


def _load() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Read the stored values with :func:`_query`, see :func:`_off_loop`."""
    return _off_loop(_query)


def ui_values() -> dict[str, Any]:
    """
    Return the values set on the admin settings page.

    Returns
    -------
    dict
        The field names and stored values of all fields that are set. Empty if the database cannot be read; this
        result is not cached, so the database is read again on the next call.
    """
    stored = _stored()
    return stored[0] if stored is not None else {}


def last_change() -> dict[str, Any]:
    """
    Return when and by whom the settings were last changed on the settings page, see :func:`change_of`. The time is
    cached with the values; the name is read on every call, so that a user renamed since is shown with the new name,
    and a user deleted since as None.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``. Both None if the database cannot be read; this
        result is not cached either.
    """
    stored = _stored()
    if stored is None:
        return change_of(None)
    return {"updated_at": stored[1]["updated_at"], "updated_by": _current_username(stored[1]["updated_by"])}


def _stored() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return the cached values and last change, read from the database on first use. None if it cannot be read."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        if _cache is not None:
            return _cache
    stored = _load()
    if stored is None:
        return None
    with _cache_lock:
        if _cache is None:  # A concurrent save may have stored newer values in the meantime
            _cache = stored
        return _cache


def store(instance: "ServiceSettings") -> None:
    """
    Replace the cached values and the last change with those of the settings just saved.
    """
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = values_of(instance), _cached_change(instance)


def invalidate() -> None:
    """Forget the cached values. They are read from the database on the next use."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = None
