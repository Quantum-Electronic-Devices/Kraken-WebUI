"""
Apply changed settings without restarting the web interface.

The web interface runs as a single uvicorn process with one event loop, which holds the MQTT listener and the live
data hub. The settings API view is async, so :func:`apply_settings` runs on that loop. Only what a changed setting is
used by is restarted:

* A change of the configuration database (group ``config_db``) closes the shared MongoDB client, so that a new one
  connects with the new settings and the site header shows whether the new database is online (see
  :mod:`configdb.status`), and restarts the watcher of the configuration database (change streams) with the new
  settings, if it was running; the clients of the change stream are told to reload.
* A change of the MQTT connection (the other fields of the group ``mqtt``) stops the MQTT listener and, if it was
  running, starts it again with the new settings on the same loop.
* A change of the history size of the live data (``realtime_history_size``) resizes the live data hub in place (the
  oldest points are dropped when shrinking), without reconnecting anything.

A change of the ``data_db`` group closes the connection pool of the sensor data database and restarts its monitor,
if it was running (see :mod:`service.datapool`).
A change of the ``web`` group sets the new log level (:func:`apply_log_level`). The session length needs no action:
it is read at every login with "keep me signed in", existing sessions keep their expiry.

The effective log level is also applied when the ASGI application is created (:func:`apply_startup_settings`, called
by :mod:`config.asgi`), because ``settings.LOGGING`` only knows the environment and the default. This is not done in
``AppConfig.ready()``, where Django discourages database queries (and the test runner would read the production
database).

With several processes (not supported), only the process that handled the request would apply the change. The other
processes keep their old settings until they are restarted.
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
