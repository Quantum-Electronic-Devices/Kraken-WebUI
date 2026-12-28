"""
The connections to the sensor data database (PostgreSQL): a connection pool for the requests and a monitor that knows
whether the database is online.

Pool
    The requests (see :mod:`configdb.datadb`) take their connections from one :class:`psycopg_pool.ConnectionPool`,
    created on first use with the effective settings; :func:`reset_pool` closes it after a change of the settings. A
    connection is checked when it is taken, so a connection broken by a restart of the server is replaced instead of
    failing the request. While the monitor knows that the database is offline, :func:`connection` fails at once instead
    of waiting for the timeout.

Monitor
    Runs on the event loop of the ASGI server, like the MQTT listener, and is started with the first WebSocket
    connection of a page. It keeps one connection open and waits on it (``LISTEN``) for the notifications of a trigger
    on the table ``sensors``, which sends the uuid of a sensor whose rows changed. They are published to the pages (see
    :func:`configdb.changes.rows_event`). Without the trigger nothing arrives; the pages then only see a change when
    they load the sensor or save it. Notifications are not kept while the monitor is not connected, so after every
    (re)connection the pages are told that they may have missed some. The server closes the connection
    when it shuts down, and TCP keepalives notice a lost network. Nothing is polled. When the connection is lost, the
    monitor connects again, first after :data:`MIN_DELAY` seconds, doubling up to :data:`MAX_DELAY`; a request that
    finds the database offline makes it try again at once. Every change of its state is pushed to the pages (the stream
    ``datadb``, see :mod:`realtime.events`). :func:`restart_monitor` restarts it after a change of the settings;
    without a (valid) host it only waits for that.

    After every (re)connection the monitor checks whether the web interface can change the table ``sensors`` (see
    :func:`write_problem`). If not, e.g. on a standby server or without the privileges, the database is ``read-only``:
    the rows can be read, but not saved. If only the table ``sensor_data`` cannot be read, the database is connected
    but ``limited``, with :data:`NO_DATA_READ_REASON`: everything works, but the configuration editor does not know
    whether a sensor has stored data (see :mod:`configdb.datadb`). The privilege may be granted or revoked while the
    monitor is connected: whoever finds out, a connection test or a request that reads the table, tells the monitor
    (:func:`report_data_read`).

With several processes (not supported), every process has its own pool and monitor.
"""

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Any

import psycopg
from asgiref.sync import sync_to_async
from psycopg_pool import ConnectionPool

from configdb.changes import get_change_hub, rows_event
from core.dbstate import CONNECTED, CONNECTING, DISCONNECTED, READ_ONLY, log_state
from core.subscription import BackgroundTask, ProcessService
from realtime import events
from realtime.hosts import format_host
from service import effective, postgres

logger = logging.getLogger(__name__)

# The state of the monitor without a host, besides the states of core.dbstate
UNCONFIGURED = "unconfigured"

# The delay in seconds before the monitor connects again; it doubles with every failed attempt up to MAX_DELAY.
MIN_DELAY = 1.0
MAX_DELAY = 30.0
# The channel of the notifications of the changes of the table "sensors". The payload is the uuid of the sensor.
CHANNEL = "sensors_changed"
# TCP keepalives of the monitor: a lost network is noticed after about 25 s without an answer.
KEEPALIVES = {"keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3}
# The size of the pool: the web interface only reads and writes a few rows per request.
POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 4

# Whether the server accepts writes and has the table "sensors", see write_problem()
WRITE_CHECK = (
    "SELECT pg_is_in_recovery(), current_setting('transaction_read_only') = 'on', to_regclass('sensors') IS NOT NULL"
)
# The privileges the web interface needs on the table "sensors", see configdb.datadb. Only if the table exists: the
# functions fail otherwise.
WRITE_PRIVILEGES = (
    "has_table_privilege('sensors', 'SELECT') AND has_table_privilege('sensors', 'INSERT') "
    "AND has_table_privilege('sensors', 'UPDATE') "
    "AND has_sequence_privilege(pg_get_serial_sequence('sensors', 'id'), 'USAGE')"
)
PRIVILEGES_CHECK = f"SELECT {WRITE_PRIVILEGES}"
# Whether the user may read the table "sensor_data"; false also without the table
DATA_READ_PRIVILEGE = "COALESCE(has_table_privilege(to_regclass('sensor_data'), 'SELECT'), false)"
DATA_READ_CHECK = f"SELECT {DATA_READ_PRIVILEGE}"
# What does not work without that privilege, for the admin
NO_DATA_READ_REASON = (
    "The user lacks SELECT on the table sensor_data: deleting a sensor always warns about its stored data, whether it "
    "has any or not."
)
# The server a standby replicates from; only visible with the role pg_read_all_stats (otherwise NULL)
PRIMARY_QUERY = "SELECT sender_host, sender_port FROM pg_stat_wal_receiver"
# Why the sensor data database cannot be changed
STANDBY_REASON = "Connected to a standby server, which is read-only. Connect to the primary instead."
PRIMARY_REASON = "Connected to a standby server, which is read-only. Connect to primary {primary} instead."
READ_ONLY_REASON = "The server only allows reading (default_transaction_read_only is on)."
NO_TABLE_REASON = "The database has no table sensors."
PRIVILEGES_REASON = (
    "The user may not change the table sensors. Grant it SELECT, INSERT and UPDATE, and USAGE on its id sequence."
)


class DataDatabaseError(Exception):
    """The sensor data database cannot be reached or returned an error. The message says why."""


class DataDatabaseNotConfigured(DataDatabaseError):
    """No host of the sensor data database is configured."""

    def __init__(self) -> None:
        super().__init__("No host of the sensor data database is configured on the settings page.")


def data_error(exc: Exception) -> DataDatabaseError:
    """Wrap an exception, shortening a failed connection and hiding the password of a URL in its message."""
    return DataDatabaseError(postgres.redact(postgres.short_error(exc)))


def make_status(state: str, reason: str | None = None, limited: bool = False) -> dict[str, Any]:
    """
    Return the status of the sensor data database.

    Parameters
    ----------
    state: str
        :data:`CONNECTING`, :data:`CONNECTED`, :data:`READ_ONLY`, :data:`DISCONNECTED` or :data:`UNCONFIGURED`.
    reason: str or None, default=None
        Why it is disconnected, read-only or limited.
    limited: bool, default=False
        Connected, but something optional does not work: a warning.

    Returns
    -------
    dict
        ``{"state": str, "connected": bool, "configured": bool, "reason": str or None, "limited": bool}``.
    """
    return {
        "state": state,
        "connected": state == CONNECTED,
        "configured": state != UNCONFIGURED,
        "reason": reason,
        "limited": limited,
    }


async def write_problem(conn: Any) -> str | None:
    """
    Return why the web interface cannot change the table ``sensors``, or None if it can.

    Parameters
    ----------
    conn: psycopg.AsyncConnection
        A connection in autocommit mode.

    Returns
    -------
    str or None
        A short hint for the administrator, shown as the status of the database.
    """
    standby, read_only, has_table = await (await conn.execute(WRITE_CHECK)).fetchone()
    if standby:
        row = await (await conn.execute(PRIMARY_QUERY)).fetchone()
        if not row or not row[0]:
            return STANDBY_REASON
        return PRIMARY_REASON.format(primary=format_host(row))
    if read_only:
        return READ_ONLY_REASON
    if not has_table:
        return NO_TABLE_REASON
    (privileged,) = await (await conn.execute(PRIVILEGES_CHECK)).fetchone()
    return None if privileged else PRIVILEGES_REASON


class Monitor(BackgroundTask):
    """
    Watches whether the sensor data database is online, see the module docstring.

    Parameters
    ----------
    settings: callable, default=effective.data_database_settings
        Returns the settings, see :func:`service.effective.data_database_settings`. Called in a thread.
    connect: callable, default=psycopg.AsyncConnection.connect
        Opens the connection with the keyword arguments of :func:`psycopg.connect`.
    """

    task_name = "data-database-monitor"

    def __init__(
        self,
        settings: Callable[[], dict[str, Any]] = effective.data_database_settings,
        connect: Callable[..., Awaitable[Any]] = psycopg.AsyncConnection.connect,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.connect = connect
        self._status = make_status(CONNECTING)
        self._lock = threading.Lock()
        self._wake: asyncio.Event | None = None
        self._delay = MIN_DELAY

    def status(self) -> dict[str, Any]:
        """Return the status, see :func:`make_status`. Thread-safe."""
        with self._lock:
            return dict(self._status)

    def _set(self, state: str, reason: str | None = None, server: str | None = None, limited: bool = False) -> None:
        """Change the status and push it to the pages. `server`, the address of the connected server, is only logged."""
        status = make_status(state, reason, limited)
        with self._lock:
            changed, self._status = status != self._status, status
        if changed:
            log_state(logger, "The sensor data database", state, reason, server)
            if limited:
                logger.warning("The sensor data database is limited: %s", reason)
            events.notify(events.DATA_DB)

    def set_limited(self, limited: bool) -> None:
        """
        Change whether the connected database is limited, and push it to the pages. Nothing changes in the other
        states: they are checked again when the monitor connects. Thread-safe: the change is made on the event loop
        of the monitor, where the pages are told (:func:`realtime.events.notify` runs there only).
        """
        task = self._task
        if task is not None and not task.get_loop().is_closed():
            task.get_loop().call_soon_threadsafe(self._apply_limited, limited)

    def _apply_limited(self, limited: bool) -> None:
        """See :meth:`set_limited`. Runs on the event loop of the monitor."""
        status = self.status()
        if status["state"] == CONNECTED and status["limited"] != limited:
            self._set(CONNECTED, NO_DATA_READ_REASON if limited else None, limited=limited)

    def start(self) -> asyncio.Task[None]:
        """Start the monitor on the running event loop."""
        self._wake = asyncio.Event()
        return super().start()

    def wake(self) -> None:
        """Connect again at once if the database is offline. Thread-safe."""
        task, wake = self._task, self._wake
        if task is not None and wake is not None and not task.get_loop().is_closed():
            task.get_loop().call_soon_threadsafe(wake.set)

    async def run(self) -> None:
        """Connect and wait on the connection until the monitor is stopped."""
        while True:
            config = await sync_to_async(self.settings)()
            if not config["host"]:
                self._set(UNCONFIGURED)
                await self._idle()
            try:
                options = postgres.connection_options(config) | KEEPALIVES
            except ValueError as exc:
                self._set(DISCONNECTED, str(exc))
                await self._idle()
            try:
                await self._watch(options)
                reason = "The server closed the connection."
            except psycopg.Error as exc:
                reason = postgres.redact(postgres.short_error(exc))
            self._set(DISCONNECTED, reason)
            await self._sleep(self._delay)
            self._delay = min(self._delay * 2, MAX_DELAY)

    @staticmethod
    async def _idle() -> None:
        """
        Wait until the monitor is stopped: there is nothing to watch without a (valid) host, until the settings change.
        The monitor stays the running monitor of the process meanwhile, so that :func:`restart_monitor` starts it
        again with the new settings and :func:`ensure_monitor_started` does not start another one.
        """
        await asyncio.get_running_loop().create_future()

    async def _watch(self, options: dict[str, Any]) -> None:
        """Connect and wait until the connection is lost."""
        conn = await self.connect(autocommit=True, **options)
        async with conn:
            await conn.execute(f"LISTEN {CHANNEL}")
            problem = await write_problem(conn)
            (reads_data,) = await (await conn.execute(DATA_READ_CHECK)).fetchone()
            self._delay = MIN_DELAY
            assert self._wake is not None
            self._wake.clear()
            if problem:
                self._set(READ_ONLY, problem)
            elif reads_data:
                self._set(CONNECTED, server=server_of(conn))
            else:
                self._set(CONNECTED, NO_DATA_READ_REASON, server_of(conn), limited=True)
            hub = get_change_hub()
            hub.publish(rows_event(None))
            async for notification in conn.notifies():
                hub.publish(rows_event(notification.payload))

    async def _sleep(self, delay: float) -> None:
        """Wait ``delay`` seconds, or until :meth:`wake` is called."""
        assert self._wake is not None
        with suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), delay)
        self._wake.clear()


def server_of(conn: Any) -> str:
    """
    Return the address of the server of a connection: ``host:port`` (an IPv6 address in brackets), or the directory of
    the UNIX socket with the port.
    """
    host, port = conn.info.host, conn.info.port
    if host.startswith("/"):
        return f"{host} (port {port})"
    return format_host((host, port))


# The monitor of this process. The class is looked up at each start: tests replace it.
_monitor = ProcessService(lambda: Monitor())  # pylint: disable=unnecessary-lambda


def ensure_monitor_started() -> Monitor:
    """
    Start the monitor of this process on the running event loop, unless it is already running, and return it.

    Raises
    ------
    RuntimeError
        If there is no running event loop.
    """
    return _monitor.ensure_started()


async def stop_monitor() -> None:
    """Stop the monitor of this process, if any. Used by tests, on changed settings and on shutdown (core.lifespan)."""
    await _monitor.stop()


async def restart_monitor() -> None:
    """Restart the monitor with the current settings, if it was started."""
    await _monitor.restart()
    events.notify(events.DATA_DB)


def get_status() -> dict[str, Any]:
    """
    Return the status of the sensor data database, see :func:`make_status`. ``connecting`` until the monitor runs.
    """
    monitor = _monitor.current
    return monitor.status() if monitor is not None else make_status(CONNECTING)


def report_data_read(readable: bool) -> None:
    """
    Tell the monitor of this process, if any, whether the user of the effective settings may read the table
    ``sensor_data``, as a connection test or a request just found out. See :meth:`Monitor.set_limited`. Thread-safe.
    """
    monitor = _monitor.current
    if monitor is not None:
        monitor.set_limited(not readable)


_pool: ConnectionPool | None = None  # pylint: disable=invalid-name
_pool_lock = threading.Lock()


def get_pool() -> Any:
    """
    Return the pool of the effective settings, created on first use.

    Raises
    ------
    DataDatabaseNotConfigured
        If no host is configured.
    DataDatabaseError
        If the host is invalid.
    """
    global _pool  # pylint: disable=global-statement
    with _pool_lock:
        if _pool is None:
            config = effective.data_database_settings()
            if not config["host"]:
                raise DataDatabaseNotConfigured()
            try:
                options = postgres.connection_options(config)
            except ValueError as exc:
                raise DataDatabaseError(str(exc)) from exc
            _pool = ConnectionPool(
                kwargs=options,
                min_size=POOL_MIN_SIZE,
                max_size=POOL_MAX_SIZE,
                timeout=float(config["timeout"]),
                check=ConnectionPool.check_connection,
                name="sensor-data",
                open=True,
            )
        return _pool


def reset_pool() -> None:
    """Close the pool and forget it. The next request creates a new one with the current settings."""
    global _pool  # pylint: disable=global-statement
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.close()


@contextmanager
def connection() -> Iterator[Any]:
    """
    Take a connection of the pool for a transaction, which is committed if the block succeeds and rolled back
    otherwise.

    Raises
    ------
    DataDatabaseNotConfigured
        If no host is configured.
    DataDatabaseError
        If the monitor knows that the database is offline, or the host is invalid.
    psycopg.Error
        If no connection could be taken or the block failed. The monitor then checks the database again.
    """
    monitor = _monitor.current
    status = monitor.status() if monitor is not None else make_status(CONNECTING)
    if status["state"] == UNCONFIGURED:
        raise DataDatabaseNotConfigured()
    if status["state"] == DISCONNECTED:
        assert monitor is not None
        monitor.wake()
        raise DataDatabaseError(status["reason"])
    try:
        with get_pool().connection() as pooled:
            yield pooled
    except psycopg.OperationalError:
        if monitor is not None:
            monitor.wake()
        raise
