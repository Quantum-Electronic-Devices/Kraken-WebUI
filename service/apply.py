"""
Apply changed settings without restarting the web interface.

The web interface runs as a single uvicorn process with one event loop, which holds the MQTT listener and the live
data hub. The settings API view is async, so :func:`apply_settings` runs on that loop. Only what a changed setting is
used by is restarted:

* ``config_db``: the shared MongoDB client is closed and connects again, so that the site header shows whether the new
  database is online (see :mod:`configdb.status`), and the watcher of the configuration database (change streams) is
  restarted, if it was running; its clients are told to reload.
* ``data_db``: the connection pool of the sensor data database is closed and its monitor restarted, if it was running
  (see :mod:`service.datapool`).
* ``mqtt``: the MQTT listener is restarted on the same loop, if it was running. A change of the history size of the
  live data alone (``realtime_history_size``) resizes the live data hub in place (the oldest points are dropped when
  shrinking), without reconnecting.
* ``web``: the new log level is set (:func:`apply_log_level`). The session length needs no action: it is read at every
  login with "keep me signed in", existing sessions keep their expiry.

The effective log level is also applied when the ASGI application is created (:func:`apply_startup_settings`, called
by :mod:`config.asgi`), because ``settings.LOGGING`` only knows the environment and the default. Not in
``AppConfig.ready()``, where Django discourages database queries (and the test runner would read the production
database).

With several processes (not supported), only the process that handled the request applies the change.
"""

import logging
from collections.abc import Collection
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings

from configdb.repository import reconnect_repository
from configdb.watcher import restart_watcher
from realtime.hub import apply_history_size
from realtime.mqtt import restart_listener
from service import datapool, effective

logger = logging.getLogger(__name__)


def apply_log_level() -> None:
    """
    Set the effective log level on the root logger and on the loggers configured in ``settings.LOGGING``.

    Other loggers inherit the level of the root logger.
    """
    level = effective.value("log_level")
    logging.getLogger().setLevel(level)
    logging_config: dict[str, Any] = settings.LOGGING
    for name in logging_config.get("loggers", {}):
        logging.getLogger(name).setLevel(level)


def apply_startup_settings() -> None:
    """
    Apply the settings that the Django settings cannot know at startup: the log level of the settings page.

    Also warns once if the credentials in the host of the configuration database replace a username or password.
    """
    apply_log_level()
    effective.warn_ignored_credentials()


# The field of the live data hub, applied in place instead of restarting the MQTT listener of its group
HISTORY_SIZE = "realtime_history_size"


async def apply_settings(changed: Collection[str] | None = None) -> None:
    """
    Apply the effective settings.

    Parameters
    ----------
    changed: collection of str or None, default=None
        The changed fields. Only what these fields are used by is applied (see the module docstring); None applies
        everything.
    """
    names = set(effective.FIELDS_BY_NAME) if changed is None else set(changed)
    groups = {effective.FIELDS_BY_NAME[name].group for name in names - {HISTORY_SIZE}}
    if effective.GROUP_DATA_DB in groups:
        await sync_to_async(datapool.reset_pool)()
        await datapool.restart_monitor()
    if effective.GROUP_CONFIG_DB in groups:
        await sync_to_async(reconnect_repository)()
        await restart_watcher()
    if HISTORY_SIZE in names:
        apply_history_size()
    if effective.GROUP_MQTT in groups:
        await restart_listener()
    if effective.GROUP_WEB in groups:
        apply_log_level()
