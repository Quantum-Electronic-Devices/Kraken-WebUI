"""Tests of the connection pool and the monitor of the sensor data database, with fake connections."""

import asyncio
from unittest import mock

import psycopg
from django.test import SimpleTestCase, TestCase, override_settings

from realtime import events
from service import datapool
from service.tests.helpers import DEFAULT_DATA_DATABASE, isolate_settings

CONFIG = DEFAULT_DATA_DATABASE | {"host": "pg:5433", "username": "kraken", "password": "secret"}
OPTIONS = {
    "host": "pg",
    "port": 5433,
    "dbname": "sensors",
    "connect_timeout": 5,
    "options": "-c statement_timeout=5000 -c lock_timeout=5000",
    "application_name": "kraken-webui",
    "user": "kraken",
    "password": "secret",
}


class FakeAsyncConnection:
    """A connection of the monitor: ``notifies()`` waits until :meth:`lose` is called."""

    def __init__(self, options):
        self.options = options
        self.statements = []
        self.closed = False
        self.lost = asyncio.Event()
        self.error = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        self.closed = True

    async def execute(self, statement):
        """Run a statement."""
        self.statements.append(statement)

    async def notifies(self):
        """Deliver one notification, which the monitor ignores, then wait until the connection is lost and raise its
        error (or end without one)."""
        yield object()
        await self.lost.wait()
        if self.error is not None:
            raise self.error

    def lose(self, error=None):
        """Lose the connection with ``error``, or end the notifications without one."""
        self.error = error
        self.lost.set()


class FakeConnector:
    """Opens fake connections; while ``refuse`` is set, connecting fails with it."""

    def __init__(self):
        self.connections = []
        self.refuse = None
        self.attempts = 0
        self.attempted = asyncio.Event()

    async def __call__(self, **options):
        self.attempts += 1
        self.attempted.set()
        if self.refuse is not None:
            raise self.refuse
        connection = FakeAsyncConnection(options)
        self.connections.append(connection)
        return connection


async def wait_for(condition, timeout=2.0):
    """Wait until ``condition()`` is true."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


class MonitorTests(SimpleTestCase):
    """The monitor follows the connection, without polling."""

    def setUp(self):
        self.changes = []
        events.add_listener(self.changes.append)
        self.addCleanup(events.remove_listener, self.changes.append)
        patcher = mock.patch.multiple(datapool, MIN_DELAY=0.01, MAX_DELAY=0.04)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.connector = FakeConnector()

    def monitor(self, config=CONFIG):
        """A started monitor with the settings ``config``."""
        monitor = datapool.Monitor(settings=lambda: config, connect=self.connector)
        monitor.start()
        return monitor

    async def test_connected_lost_and_back(self):
        """Lost connections are noticed and connected again; every change is pushed."""
        monitor = self.monitor()
        try:
            self.assertEqual(monitor.status()["state"], datapool.CONNECTING)
            await wait_for(lambda: monitor.status()["connected"])
            connection = self.connector.connections[0]
            self.assertEqual(connection.options, OPTIONS | datapool.KEEPALIVES | {"autocommit": True})
            self.assertEqual(connection.statements, [f"LISTEN {datapool.CHANNEL}"])
            self.assertTrue(monitor.running)
            self.assertEqual(
                monitor.status(), {"state": "connected", "connected": True, "configured": True, "reason": None}
            )

            connection.lose(psycopg.OperationalError("server closed the connection unexpectedly\nHint"))
            await wait_for(lambda: len(self.connector.connections) == 2 and monitor.status()["connected"])
            self.assertTrue(connection.closed)
            self.assertEqual(self.changes, [events.DATA_DB] * 3)  # connected, disconnected, connected

            # A connection that just ends is lost, too
            self.connector.connections[1].lose()
            await wait_for(lambda: len(self.connector.connections) == 3 and monitor.status()["connected"])
        finally:
            await monitor.stop()
        self.assertFalse(monitor.running)
        self.assertTrue(self.connector.connections[2].closed)

    async def test_offline(self):
        """While the server is offline, the delay doubles; a wake-up tries again at once."""
        self.connector.refuse = psycopg.OperationalError(
            'connection failed: connection to server at "pg", port 5433 failed: Connection refused\nIs the server ...'
        )
        monitor = self.monitor()
        try:
            await wait_for(lambda: self.connector.attempts >= 4)
            self.assertEqual(
                monitor.status(),
                {
                    "state": "disconnected",
                    "connected": False,
                    "configured": True,
                    "reason": 'connection to server at "pg", port 5433 failed: Connection refused',
                },
            )
            self.assertEqual(monitor._delay, datapool.MAX_DELAY)  # pylint: disable=protected-access
            self.assertEqual(self.changes, [events.DATA_DB])  # Only the first failure is a change
            with mock.patch.object(datapool, "MAX_DELAY", 60.0):
                monitor._delay = 60.0  # pylint: disable=protected-access
                await asyncio.sleep(0.05)  # The monitor waits now
                attempts = self.connector.attempts
                self.connector.attempted.clear()
                self.connector.refuse = None
                monitor.wake()
                await wait_for(lambda: monitor.status()["connected"])
            self.assertEqual(self.connector.attempts, attempts + 1)
            self.assertEqual(monitor._delay, datapool.MIN_DELAY)  # pylint: disable=protected-access
        finally:
            await monitor.stop()

    async def test_unconfigured(self):
        """Without a host there is nothing to watch: the monitor ends until the settings change."""
        monitor = self.monitor(DEFAULT_DATA_DATABASE)
        await wait_for(lambda: not monitor.running)
        self.assertEqual(
            monitor.status(), {"state": "unconfigured", "connected": False, "configured": False, "reason": None}
        )
        self.assertEqual(self.connector.attempts, 0)
        await monitor.stop()

    async def test_invalid_host(self):
        """An invalid host is reported and not tried again."""
        monitor = self.monitor(CONFIG | {"host": "pg:99999"})
        await wait_for(lambda: not monitor.running)
        self.assertEqual(monitor.status()["state"], datapool.DISCONNECTED)
        self.assertIn("with a port between 1 and 65535", monitor.status()["reason"])
        self.assertEqual(self.connector.attempts, 0)

    async def test_password_hidden(self):
        """A password of a URL echoed by an error is hidden."""
        host = "postgres://kraken:s%40cret@pg/x"
        self.connector.refuse = psycopg.OperationalError(f"no {host}")
        monitor = self.monitor(CONFIG | {"host": host})
        try:
            await wait_for(lambda: monitor.status()["reason"] is not None)
            self.assertEqual(monitor.status()["reason"], "no postgres://kraken:********@pg/x")
        finally:
            await monitor.stop()

    def test_not_started(self):
        """A monitor that was not started is not running and cannot be woken; stopping it is a no-op."""
        monitor = datapool.Monitor()
        self.assertFalse(monitor.running)
        monitor.wake()
        asyncio.run(monitor.stop())


class ProcessMonitorTests(SimpleTestCase):
    """The monitor of the process."""

    def setUp(self):
        self.addCleanup(lambda: asyncio.run(datapool.stop_monitor()))
        patcher = mock.patch.object(datapool.Monitor, "start")
        self.start = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(datapool.Monitor, "running", new_callable=mock.PropertyMock, return_value=True)
        self.running = patcher.start()
        self.addCleanup(patcher.stop)

    async def test_start_stop_restart(self):
        """The monitor is started once, restarted only if it was running, and reports connecting until it runs."""
        self.assertEqual(datapool.get_status()["state"], datapool.CONNECTING)
        await datapool.restart_monitor()  # Not running: not started
        self.start.assert_not_called()
        monitor = datapool.ensure_monitor_started()
        self.assertIs(datapool.ensure_monitor_started(), monitor)
        self.start.assert_called_once_with()
        self.assertEqual(datapool.get_status(), monitor.status())
        with mock.patch.object(events, "notify") as notify:
            await datapool.restart_monitor()
        notify.assert_called_once_with(events.DATA_DB)
        self.assertIsNot(datapool.ensure_monitor_started(), monitor)
        self.running.return_value = False
        replacement = datapool.ensure_monitor_started()
        self.assertEqual(self.start.call_count, 3)
        await datapool.stop_monitor()
        await datapool.stop_monitor()
        self.assertIsNot(datapool.ensure_monitor_started(), replacement)

    def test_needs_event_loop(self):
        """The monitor runs on the event loop of the server."""
        with self.assertRaises(RuntimeError):
            datapool.ensure_monitor_started()


class FakePool:
    """A pool of fake connections, see :class:`service.tests.fake_postgres.FakeServer`."""

    instances: list["FakePool"] = []
    check_connection = object()

    def __init__(self, **options):
        self.options = options
        self.closed = False
        self.connections = []
        FakePool.instances.append(self)

    def connection(self):
        """A connection in a transaction."""
        connection = mock.MagicMock()
        connection.__enter__.return_value = connection
        self.connections.append(connection)
        return connection

    def close(self):
        """Close the pool."""
        self.closed = True


@override_settings(KRAKEN_DATA_DATABASE=CONFIG)
class PoolTests(TestCase):
    """The pool of the requests."""

    def setUp(self):
        isolate_settings(self)
        FakePool.instances.clear()
        patcher = mock.patch.object(datapool, "ConnectionPool", FakePool)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(datapool.reset_pool)

    def test_pool(self):
        """The pool is created once with the effective settings, and closed on a reset."""
        datapool.get_pool()
        pool = FakePool.instances[0]
        self.assertIs(datapool.get_pool(), pool)
        self.assertEqual(pool.options["kwargs"], OPTIONS)
        self.assertEqual(
            {key: pool.options[key] for key in ("min_size", "max_size", "timeout", "name", "open")},
            {"min_size": 1, "max_size": 4, "timeout": 5.0, "name": "sensor-data", "open": True},
        )
        self.assertIs(pool.options["check"], FakePool.check_connection)
        datapool.reset_pool()
        datapool.reset_pool()
        self.assertTrue(pool.closed)
        self.assertIsNot(datapool.get_pool(), pool)

    def test_not_configured(self):
        """Without a host there is no pool."""
        with override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE):
            with self.assertRaises(datapool.DataDatabaseNotConfigured):
                datapool.get_pool()

    def test_invalid_host(self):
        """An invalid host is an error of the sensor data database."""
        with override_settings(KRAKEN_DATA_DATABASE=CONFIG | {"host": "pg:99999"}):
            with self.assertRaisesRegex(datapool.DataDatabaseError, "with a port between 1 and 65535"):
                datapool.get_pool()

    def test_connection(self):
        """A connection of the pool; without a monitor it is always tried."""
        with datapool.connection() as connection:
            self.assertIs(connection, FakePool.instances[0].connections[0])

    def with_monitor(self, state, reason=None):
        """Install a monitor in the given state."""
        monitor = datapool.Monitor()
        monitor._status = datapool.make_status(state, reason)  # pylint: disable=protected-access
        monitor.wake = mock.Mock()
        patcher = mock.patch.object(datapool, "_monitor", monitor)
        patcher.start()
        self.addCleanup(patcher.stop)
        return monitor

    def test_offline(self):
        """While the monitor knows that the database is offline, a request fails at once and wakes it."""
        monitor = self.with_monitor(datapool.DISCONNECTED, "connection refused")
        with self.assertRaisesRegex(datapool.DataDatabaseError, "^connection refused$"):
            with datapool.connection():
                pass  # pragma: no cover
        monitor.wake.assert_called_once_with()
        self.assertEqual(FakePool.instances, [])

    def test_unconfigured(self):
        """The monitor knows that no host is configured."""
        self.with_monitor(datapool.UNCONFIGURED)
        with self.assertRaises(datapool.DataDatabaseNotConfigured):
            with datapool.connection():
                pass  # pragma: no cover

    def test_failure_wakes_monitor(self):
        """A failed connection makes the monitor check the database; other errors do not."""
        monitor = self.with_monitor(datapool.CONNECTED)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with datapool.connection():
                raise psycopg.errors.InsufficientPrivilege("permission denied")
        monitor.wake.assert_not_called()
        with self.assertRaises(psycopg.OperationalError):
            with datapool.connection():
                raise psycopg.OperationalError("server closed the connection")
        monitor.wake.assert_called_once_with()
        datapool._monitor = None  # pylint: disable=protected-access
        with self.assertRaises(psycopg.OperationalError):
            with datapool.connection():
                raise psycopg.OperationalError("server closed the connection")


class StatusTests(SimpleTestCase):
    """The status documents."""

    def test_make_status(self):
        """Connected and configured follow from the state."""
        self.assertEqual(
            datapool.make_status(datapool.UNCONFIGURED),
            {"state": "unconfigured", "connected": False, "configured": False, "reason": None},
        )
        self.assertEqual(datapool.make_status(datapool.DISCONNECTED, "x")["reason"], "x")

    def test_data_error(self):
        """Errors are shortened, passwords hidden."""
        error = datapool.data_error(psycopg.OperationalError("connection failed: no postgres://u:pw@pg/x\nHint"))
        self.assertEqual(str(error), "no postgres://u:********@pg/x")
