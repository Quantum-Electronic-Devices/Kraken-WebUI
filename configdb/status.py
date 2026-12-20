"""
Whether the configuration database (MongoDB) is online, for the site header.

The client of the shared repository (see :func:`configdb.repository.get_repository`) monitors its servers itself: the
driver checks them in the background and reports every change of the topology. A :class:`TopologyMonitor` is
registered with that client and turns these reports into a status (see :func:`make_status`):

``connecting``
    The client has not heard from every server yet, e.g. right after the start or after the settings were changed. The
    driver checks the servers one by one: a replica set may report a secondary before its primary.
``connected``
    A server accepts writes (a standalone server or the primary of a replica set).
``read-only``
    The configuration can be read, but not saved: the client is connected directly to a member of a replica set that
    does not accept writes (e.g. a secondary with ``directConnection=true`` in the host), or the user may not change
    the database. The reason tells why.

The privileges of the user are checked after every (re)connection with the check of the monitor (see
:func:`new_monitor`), in a thread of its own: the driver must not wait for the server in its reports.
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
from collections.abc import Callable
from typing import Any

import pymongo.errors
from pymongo import monitoring

from core.dbstate import CONNECTED, CONNECTING, DISCONNECTED, READ_ONLY, log_state
from realtime import events
from realtime.hosts import format_host
from service.mongo_errors import error_message

logger = logging.getLogger(__name__)

# The reason if no server accepts writes, but the driver reported no error, e.g. a replica set without a primary.
NO_PRIMARY_REASON = "No server of the configuration database accepts writes."

# The reason if connected directly to a secondary member of a replica set, e.g. with directConnection=true in the host,
# while the primary is not known (e.g. during an election), and if it is
# (the secondary names it). Formatted with the name of the replica set.
READ_ONLY_REASON = (
    "Connected to a secondary member of a replica set. Connect to the whole replica set instead: "
    "add ?replicaSet={replica_set} to the host and remove directConnection=true."
)
PRIMARY_REASON = (
    "Connected to a secondary member of a replica set. Connect to primary {primary} instead, or to the whole "
    "replica set: add ?replicaSet={replica_set} to the host and remove directConnection=true."
)


def make_status(state: str, reason: str | None = None) -> dict[str, Any]:
    """
    Return the status of the configuration database.

    Parameters
    ----------
    state: str
        :data:`CONNECTING`, :data:`CONNECTED`, :data:`READ_ONLY` or :data:`DISCONNECTED`.
    reason: str or None, default=None
        Why it is disconnected or read-only.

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


def address_of(address: tuple[str, int | None] | None) -> str | None:
    """
    Return a server address of the driver as ``host:port`` (an IPv6 address in brackets), a socket path without a port
    as it is, None for None.
    """
    if address is None:
        return None
    host, port = address
    return host if port is None else format_host((host, port))


def _set(monitor: TopologyMonitor | None, state: str, reason: str | None = None, server: str | None = None) -> None:
    """
    Change the status if `monitor` is the current one (None: always), and push it to the pages. `server`, the address
    of the server that accepts writes, is only logged.
    """
    global _status  # pylint: disable=global-statement
    status = make_status(state, reason)
    with _lock:
        if monitor is not None and monitor is not _current:
            return
        changed, _status, loop = status != _status, status, _loop
    if not changed:
        return
    log_state(logger, "The configuration database", state, reason, server)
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
    reports, and the monitors of the previous clients are ignored from now on. The client, once created, is given to
    the monitor with :meth:`TopologyMonitor.set_check`.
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
    servers = description.server_descriptions().values()
    if description.has_writable_server():
        # A direct connection to a single server always counts as writable for the driver, even to a secondary
        if any(server.is_writable for server in servers):
            return CONNECTED, None
        replica_set = next((server.replica_set_name for server in servers if server.replica_set_name), "<name>")
        primaries = [server.primary for server in servers if server.primary]
        if primaries:
            return READ_ONLY, PRIMARY_REASON.format(primary=format_host(primaries[0]), replica_set=replica_set)
        return READ_ONLY, READ_ONLY_REASON.format(replica_set=replica_set)
    # The driver reports the servers one by one, e.g. a secondary before the primary it names: until every server
    # answered or failed, the client is still connecting
    if not servers or any(not server.is_server_type_known and not server.error for server in servers):
        return CONNECTING, None
    errors = [error_message(server.error) for server in servers if server.error]
    if errors and not any(server.is_server_type_known for server in servers):
        return DISCONNECTED, errors[0]
    return DISCONNECTED, NO_PRIMARY_REASON


class TopologyMonitor(monitoring.TopologyListener):  # pylint: disable=too-many-instance-attributes
    """Turns the topology reports of one client into the status, see the module docstring."""

    def __init__(self) -> None:
        self.check: Callable[[], str | None] | None = None
        self.checking: threading.Thread | None = None  # the last check, for the tests
        self._lock = threading.Lock()
        # Counts the connections and their losses: the result of a check is dropped if its connection is gone
        self._connection = 0
        self._connected = False
        self._pending = False  # whether the check of the current connection is still running
        self._problem: str | None = None  # the result of the last check
        self._server: str | None = None  # the address of the server that accepts writes, for the log

    def set_check(self, check: Callable[[], str | None]) -> None:
        """
        Check after every (re)connection whether the configuration can be saved: `check` returns why not (the status is
        then :data:`READ_ONLY`), or None. Runs at once if the client is connected already.
        """
        with self._lock:
            self.check = check
            if self._connected:
                self._start_check(check)

    def _start_check(self, check: Callable[[], str | None]) -> None:
        """Run `check` in a thread of its own; the status stays as it is until it is done. Call with the lock."""
        self._pending = True
        self.checking = threading.Thread(
            target=self._run_check, args=(check, self._connection), name="configdb-write-check", daemon=True
        )
        self.checking.start()

    def opened(self, event: monitoring.TopologyOpenedEvent) -> None:
        """The client started monitoring: nothing is known yet."""

    def description_changed(self, event: monitoring.TopologyDescriptionChangedEvent) -> None:
        """The driver learned something new about the servers: after a (re)connection, check the privileges."""
        state, reason = status_of(event.new_description)
        servers = event.new_description.server_descriptions().values()
        writable = [server.address for server in servers if server.is_writable]
        with self._lock:
            self._server = address_of(writable[0]) if writable else None
            reconnected = state == CONNECTED and not self._connected
            if reconnected or (self._connected and state != CONNECTED):
                self._connection += 1
                self._pending = False
            self._connected = state == CONNECTED
            problem = self._problem
            if reconnected and self.check is not None:
                self._start_check(self.check)
            if self._pending:
                # Also for further reports of the connected client, e.g. the next member of a replica set: the check
                # sets the status
                return
        if state == CONNECTED and problem:
            _set(self, READ_ONLY, problem)
        else:
            _set(self, state, reason, server=self._server)

    def _run_check(self, check: Callable[[], str | None], connection: int) -> None:
        """Check whether the configuration can be saved and set the status, unless the connection was lost since."""
        try:
            problem = check()
        except pymongo.errors.PyMongoError as exc:
            # The driver reports a lost connection itself; the privileges are checked again after the reconnection
            logger.warning("Cannot check whether the configuration database can be changed: %s", error_message(exc))
            problem = None
        with self._lock:
            if connection != self._connection:
                return
            self._pending = False
            self._problem = problem
            if problem:
                _set(self, READ_ONLY, problem)
            else:
                _set(self, CONNECTED, server=self._server)

    def closed(self, event: monitoring.TopologyClosedEvent) -> None:
        """The client was closed, e.g. because the settings were changed: a new client takes over."""
