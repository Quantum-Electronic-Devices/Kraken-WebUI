"""
Whether the configuration database (MongoDB) is online, for the site header.

The client of the shared repository (see :func:`configdb.repository.get_repository`) monitors its servers itself: the
driver checks them in the background and reports every change of the topology. A :class:`TopologyMonitor` is
registered with that client and turns these reports into a status (see :func:`make_status`):

``connecting``
    The client has not reached a server yet, e.g. right after the start or after the settings were changed.
``connected``
    A server accepts writes (a standalone server or the primary of a replica set).
``disconnected``
    No server accepts writes, with the error of the driver as the reason, e.g. the server is down.

Each change is pushed to the pages (the ``configdb`` stream, see :mod:`realtime.events`). The driver reports from its
own threads, while the listeners of the changes run on the event loop of the ASGI server: :func:`bind_loop` (called by
the WebSocket consumers) names that loop, and the changes are handed over to it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from pymongo import monitoring

from realtime import events

logger = logging.getLogger(__name__)

CONNECTING = "connecting"
CONNECTED = "connected"
DISCONNECTED = "disconnected"

# The reason if no server accepts writes, but the driver reported no error, e.g. a replica set without a primary.
NO_PRIMARY_REASON = "No server of the configuration database accepts writes."


def make_status(state: str, reason: str | None = None) -> dict[str, Any]:
    """
    Return the status of the configuration database.

    Parameters
    ----------
    state: str
        :data:`CONNECTING`, :data:`CONNECTED` or :data:`DISCONNECTED`.
    reason: str or None, default=None
        Why it is disconnected.

    Returns
    -------
    dict
        ``{"state": str, "connected": bool, "reason": str or None}``.
    """
    return {"state": state, "connected": state == CONNECTED, "reason": reason}


_status = make_status(CONNECTING)
_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None  # pylint: disable=invalid-name
# The monitor of the current client; the reports of the monitors of closed clients are ignored.
_current: TopologyMonitor | None = None  # pylint: disable=invalid-name


def get_status() -> dict[str, Any]:
    """Return the status, see :func:`make_status`. Thread-safe."""
    with _lock:
        return dict(_status)


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """
    Push the changes of the status to the listeners on `loop` from now on.

    Parameters
    ----------
    loop: asyncio.AbstractEventLoop
        The event loop of the ASGI server.
    """
    global _loop  # pylint: disable=global-statement
    with _lock:
        _loop = loop


def _set(monitor: TopologyMonitor | None, state: str, reason: str | None = None) -> None:
    """Change the status if `monitor` is the current one (None: always), and push it to the pages."""
    global _status  # pylint: disable=global-statement
    status = make_status(state, reason)
    with _lock:
        if monitor is not None and monitor is not _current:
            return
        changed, _status, loop = status != _status, status, _loop
    if not changed:
        return
    if state == DISCONNECTED:
        logger.warning("The configuration database is offline: %s", reason)
    else:
        logger.info("The configuration database is %s.", state)
    if loop is not None:
        try:
            loop.call_soon_threadsafe(events.notify, events.CONFIG_DB)
        except RuntimeError:  # the loop is closed, e.g. at the shutdown
            pass


def report_error(monitor: TopologyMonitor, reason: str) -> None:
    """
    The client of `monitor` could not be created, e.g. the host is not a valid MongoDB URI.

    Parameters
    ----------
    monitor: TopologyMonitor
        The monitor of the client, see :func:`new_monitor`.
    reason: str
        The error.
    """
    _set(monitor, DISCONNECTED, reason)


def new_monitor() -> TopologyMonitor:
    """
    Return the monitor for a new client of the shared repository. The status is :data:`CONNECTING` until the client
    reports, and the monitors of the previous clients are ignored from now on.
    """
    global _current  # pylint: disable=global-statement
    monitor = TopologyMonitor()
    with _lock:
        _current = monitor
    _set(None, CONNECTING)
    return monitor


def status_of(description: Any) -> tuple[str, str | None]:
    """
    Return the state and the reason of a topology.

    Parameters
    ----------
    description: pymongo.topology_description.TopologyDescription
        The topology reported by the driver.

    Returns
    -------
    tuple
        ``(state, reason)``, see :func:`make_status`.
    """
    if description.has_writable_server():
        return CONNECTED, None
    errors = [str(server.error) for server in description.server_descriptions().values() if server.error]
    if errors:
        return DISCONNECTED, errors[0]
    if any(server.is_server_type_known for server in description.server_descriptions().values()):
        return DISCONNECTED, NO_PRIMARY_REASON
    return CONNECTING, None


class TopologyMonitor(monitoring.TopologyListener):
    """Turns the topology reports of one client into the status, see the module docstring."""

    def opened(self, event: monitoring.TopologyOpenedEvent) -> None:
        """The client started monitoring: nothing is known yet."""

    def description_changed(self, event: monitoring.TopologyDescriptionChangedEvent) -> None:
        """The driver learned something new about the servers."""
        _set(self, *status_of(event.new_description))

    def closed(self, event: monitoring.TopologyClosedEvent) -> None:
        """The client was closed, e.g. because the settings were changed: a new client takes over."""
