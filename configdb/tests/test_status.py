"""Tests of the status of the configuration database (configdb.status)."""

import asyncio
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from configdb import status
from realtime import events


def server(error=None, known=False, writable=False):
    """A server description of the driver."""
    return SimpleNamespace(error=error, is_server_type_known=known, is_writable=writable)


def topology(writable=False, servers=()):
    """A topology description of the driver."""
    return SimpleNamespace(has_writable_server=lambda: writable, server_descriptions=lambda: dict(enumerate(servers)))


def changed(description):
    """A report of the driver."""
    return SimpleNamespace(new_description=description)


class StatusTests(SimpleTestCase):
    """The status follows the reports of the client of the shared repository."""

    def setUp(self):
        # The status is global: restore it after each test
        saved = (status._status, status._loop, status._current)  # pylint: disable=protected-access

        def restore():
            status._status, status._loop, status._current = saved  # pylint: disable=protected-access

        self.addCleanup(restore)
        self.notified = []
        events.add_listener(self.notified.append)
        self.addCleanup(events.remove_listener, self.notified.append)

    def test_states(self):
        """Writable: connected. Errors: disconnected with the first one. Known servers, none writable: no primary."""
        primary = topology(writable=True, servers=[server(known=True), server(known=True, writable=True)])
        self.assertEqual(status.status_of(primary), (status.CONNECTED, None))
        # The driver counts a direct connection to a secondary as writable
        secondary = topology(writable=True, servers=[server(known=True)])
        self.assertEqual(status.status_of(secondary), (status.READ_ONLY, status.READ_ONLY_REASON))
        refused = topology(servers=[server(), server(error=ConnectionRefusedError("refused")), server(error="later")])
        self.assertEqual(status.status_of(refused), (status.DISCONNECTED, "refused"))
        no_primary = topology(servers=[server(known=True)])
        self.assertEqual(status.status_of(no_primary), (status.DISCONNECTED, status.NO_PRIMARY_REASON))
        self.assertEqual(status.status_of(topology(servers=[server()])), (status.CONNECTING, None))
        self.assertEqual(
            status.make_status(status.CONNECTED), {"state": "connected", "connected": True, "reason": None}
        )

    def test_reports(self):
        """The reports of the current monitor change the status and are pushed on the bound loop."""
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        status.bind_loop(loop)
        monitor = status.new_monitor()
        self.assertEqual(status.get_status(), status.make_status(status.CONNECTING))
        monitor.opened(None)
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(changed(topology(servers=[server(error="refused")])))
        self.assertEqual(status.get_status(), status.make_status(status.DISCONNECTED, "refused"))
        self.assertIn("The configuration database is offline: refused", logs.output[0])
        monitor.description_changed(changed(topology(servers=[server(error="refused")])))  # No change
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=[server(known=True)])))
        self.assertEqual(status.get_status(), status.make_status(status.READ_ONLY, status.READ_ONLY_REASON))
        self.assertIn("The configuration database is read-only: The configuration database cannot save", logs.output[0])
        with self.assertLogs("configdb.status", "INFO") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=[server(writable=True)])))
        self.assertEqual(status.get_status()["state"], status.CONNECTED)
        self.assertIn("The configuration database is connected.", logs.output[0])
        monitor.closed(None)
        self.assertEqual(self.notified, [])
        loop.run_until_complete(asyncio.sleep(0))  # The changes are handed over to the loop
        self.assertEqual(self.notified, [events.CONFIG_DB] * 3)

    def test_replaced_monitor(self):
        """The reports of the monitor of a replaced client are ignored."""
        old = status.new_monitor()
        status.new_monitor()
        old.description_changed(changed(topology(writable=True, servers=[server(writable=True)])))
        self.assertEqual(status.get_status()["state"], status.CONNECTING)
        status.report_error(old, "Bad host")
        self.assertEqual(status.get_status()["state"], status.CONNECTING)

    def test_without_loop(self):
        """Without a bound loop, or with a closed one, the status changes without being pushed."""
        status._loop = None  # pylint: disable=protected-access
        monitor = status.new_monitor()
        monitor.description_changed(changed(topology(writable=True, servers=[server(writable=True)])))
        self.assertTrue(status.get_status()["connected"])
        loop = mock.Mock()
        loop.call_soon_threadsafe.side_effect = RuntimeError("Event loop is closed")
        status.bind_loop(loop)
        status.report_error(monitor, "Bad host")
        self.assertEqual(status.get_status(), status.make_status(status.DISCONNECTED, "Bad host"))
        loop.call_soon_threadsafe.assert_called_once_with(events.notify, events.CONFIG_DB)
