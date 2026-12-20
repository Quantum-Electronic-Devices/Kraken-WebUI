"""Tests of the status of the configuration database (configdb.status)."""

import asyncio
import threading
from types import SimpleNamespace
from unittest import mock

import pymongo.errors
from django.test import SimpleTestCase

from configdb import status
from realtime import events
from service.tests.helpers import SERVER_RESPONSE_PARTS, refused_by_server


def server(error=None, known=False, writable=False, primary=None, **fields):
    """A server description of the driver (``replica_set``, ``address``: the other fields)."""
    return SimpleNamespace(
        error=error,
        is_server_type_known=known,
        is_writable=writable,
        primary=primary,
        replica_set_name=fields.get("replica_set"),
        address=fields.get("address", ("db1", 27017)),
    )


def topology(writable=False, servers=()):
    """A topology description of the driver."""
    return SimpleNamespace(has_writable_server=lambda: writable, server_descriptions=lambda: dict(enumerate(servers)))


def changed(description):
    """A report of the driver."""
    return SimpleNamespace(new_description=description)


class StatusTests(SimpleTestCase):
    """The status follows the reports of the client of the shared repository."""

    def setUp(self):
        # The status is global, and other tests change it with the client of the shared repository: start each test
        # from the status of a new process, and restore it afterwards
        saved = (status._status, status._loop, status._current)  # pylint: disable=protected-access

        def restore():
            status._status, status._loop, status._current = saved  # pylint: disable=protected-access

        self.addCleanup(restore)
        status._status, status._loop, status._current = (  # pylint: disable=protected-access
            status.make_status(status.CONNECTING),
            None,
            None,
        )
        self.notified: list[str] = []
        events.add_listener(self.notified.append)
        self.addCleanup(events.remove_listener, self.notified.append)

    def test_states(self):
        """Writable: connected. Errors: disconnected with the first one. Known servers, none writable: no primary."""
        primary = topology(writable=True, servers=[server(known=True), server(known=True, writable=True)])
        self.assertEqual(status.status_of(primary), (status.CONNECTED, None))
        # The driver counts a direct connection to a secondary as writable
        secondary = topology(writable=True, servers=[server(known=True, replica_set="rs0")])
        self.assertEqual(
            status.status_of(secondary),
            (
                status.READ_ONLY,
                "Connected to a secondary member of a replica set. Connect to the whole replica set instead: "
                "add ?replicaSet=rs0 to the host and remove directConnection=true.",
            ),
        )
        # The secondary names the primary
        for primary, shown in ((("db1", 27017), "db1:27017"), (("::1", 27018), "[::1]:27018")):
            secondary = topology(writable=True, servers=[server(known=True, primary=primary, replica_set="rs0")])
            self.assertEqual(
                status.status_of(secondary),
                (
                    status.READ_ONLY,
                    f"Connected to a secondary member of a replica set. Connect to primary {shown} instead, or to the "
                    "whole replica set: add ?replicaSet=rs0 to the host and remove directConnection=true.",
                ),
            )
        refused = topology(servers=[server(error=ConnectionRefusedError("refused")), server(error="later")])
        self.assertEqual(status.status_of(refused), (status.DISCONNECTED, "refused"))
        no_primary = topology(servers=[server(known=True)])
        self.assertEqual(status.status_of(no_primary), (status.DISCONNECTED, status.NO_PRIMARY_REASON))
        # Some answered, none accepts writes, the others failed: no primary
        no_primary = topology(servers=[server(known=True), server(error="refused")])
        self.assertEqual(status.status_of(no_primary), (status.DISCONNECTED, status.NO_PRIMARY_REASON))
        # Not every server answered or failed yet: still connecting, e.g. a secondary answered before the primary
        for servers in ([server()], [server(known=True), server()], [server(error="refused"), server()], []):
            self.assertEqual(status.status_of(topology(servers=servers)), (status.CONNECTING, None))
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
        monitor.opened(mock.Mock())
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(changed(topology(servers=[server(error="refused")])))
        self.assertEqual(status.get_status(), status.make_status(status.DISCONNECTED, "refused"))
        self.assertIn("The configuration database is offline: refused", logs.output[0])
        monitor.description_changed(changed(topology(servers=[server(error="refused")])))  # No change
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=[server(known=True)])))
        reason = status.READ_ONLY_REASON.format(replica_set="<name>")  # The name is unknown
        self.assertEqual(status.get_status(), status.make_status(status.READ_ONLY, reason))
        self.assertIn("The configuration database is read-only: Connected to a secondary member", logs.output[0])
        with self.assertLogs("configdb.status", "INFO") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=[server(writable=True)])))
        self.assertEqual(status.get_status()["state"], status.CONNECTED)
        self.assertIn("The configuration database is connected (db1:27017).", logs.output[0])
        monitor.closed(mock.Mock())
        self.assertEqual(self.notified, [])
        loop.run_until_complete(asyncio.sleep(0))  # The changes are handed over to the loop
        self.assertEqual(self.notified, [events.CONFIG_DB] * 3)

    def test_replica_set_at_the_start(self):
        """The driver reports a secondary before the primary it names: no offline warning while connecting."""
        monitor = status.new_monitor()
        secondary = server(known=True, primary=("db1", 27017), replica_set="rs0")
        with self.assertNoLogs("configdb.status", "WARNING"):
            monitor.description_changed(changed(topology(servers=[secondary, server()])))
            self.assertEqual(status.get_status(), status.make_status(status.CONNECTING))
            monitor.description_changed(
                changed(topology(writable=True, servers=[secondary, server(known=True, writable=True)]))
            )
        self.assertEqual(status.get_status()["state"], status.CONNECTED)

    def test_address(self):
        """The address of the server that accepts writes, as host:port (a socket path as it is)."""
        self.assertEqual(status.address_of(("db1", 27017)), "db1:27017")
        self.assertEqual(status.address_of(("::1", 27018)), "[::1]:27018")
        self.assertEqual(status.address_of(("/tmp/mongodb-27017.sock", None)), "/tmp/mongodb-27017.sock")
        self.assertIsNone(status.address_of(None))

    def test_no_credentials_in_the_log(self):
        """The address comes from the driver, which leaves out the user name and password of the link."""
        client: pymongo.MongoClient[dict] = pymongo.MongoClient(
            "mongodb://kraken-webui:s3cret@db1:27018/kraken?replicaSet=rs0&authSource=admin", connect=False
        )
        self.addCleanup(client.close)
        servers = [
            server(writable=True, address=address) for address in client.topology_description.server_descriptions()
        ]
        monitor = status.new_monitor()
        with self.assertLogs("configdb.status", "INFO") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=servers)))
        self.assertEqual(logs.output, ["INFO:configdb.status:The configuration database is connected (db1:27018)."])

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

    def test_write_check(self):
        """After every (re)connection the check tells whether the configuration can be saved."""
        status._loop = None  # pylint: disable=protected-access
        monitor = status.new_monitor()
        up = changed(topology(writable=True, servers=[server(writable=True)]))
        down = changed(topology(servers=[server(error="refused")]))
        # Not connected yet: nothing to check
        monitor.set_check(lambda: "never")
        self.assertIsNone(monitor.checking)
        # Connected before the client was given to the monitor: checked at once
        monitor = status.new_monitor()
        monitor.description_changed(up)
        self.assertEqual(status.get_status()["state"], status.CONNECTED)
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.set_check(lambda: "The user may not change the database.")
            assert monitor.checking is not None
            monitor.checking.join()
        self.assertEqual(
            status.get_status(), status.make_status(status.READ_ONLY, "The user may not change the database.")
        )
        self.assertIn("read-only: The user may not change the database.", logs.output[0])
        # Another report of the connected client keeps the result without checking again
        checking = monitor.checking
        monitor.description_changed(up)
        self.assertIs(monitor.checking, checking)
        self.assertEqual(status.get_status()["state"], status.READ_ONLY)
        # After a reconnection the privileges are checked again; the status stays as it is meanwhile
        with self.assertLogs("configdb.status", "WARNING"):
            monitor.description_changed(down)
        monitor.check = lambda: None
        monitor.description_changed(up)
        assert monitor.checking is not None
        monitor.checking.join()
        self.assertEqual(status.get_status(), status.make_status(status.CONNECTED))

    def test_write_check_fails_or_is_outdated(self):
        """A failing check counts as writable; the result of a check is dropped after a newer report."""
        status._loop = None  # pylint: disable=protected-access
        monitor = status.new_monitor()
        up = changed(topology(writable=True, servers=[server(writable=True)]))

        def fail():
            raise pymongo.errors.AutoReconnect("reset")

        monitor.set_check(fail)
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(up)
            assert monitor.checking is not None
            monitor.checking.join()
        self.assertIn("Cannot check whether the configuration database can be changed: reset", logs.output[0])
        self.assertEqual(status.get_status()["state"], status.CONNECTED)
        # A slow check of the previous connection
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return "outdated"

        with self.assertLogs("configdb.status", "WARNING"):
            monitor.description_changed(changed(topology(servers=[server(error="refused")])))
        monitor.check = slow
        monitor.description_changed(up)
        started.wait(5)
        monitor.description_changed(changed(topology()))  # Connecting again, without a result yet
        release.set()
        assert monitor.checking is not None
        monitor.checking.join()
        self.assertEqual(status.get_status()["state"], status.CONNECTING)

    def test_server_response_not_shown(self):
        """The message of the server is logged and shown, never its whole response with the signed cluster time."""
        status._loop = None  # pylint: disable=protected-access
        monitor = status.new_monitor()
        error = refused_by_server("not authorized on admin to execute command { connectionStatus: 1 }")

        def fail():
            raise error

        monitor.set_check(fail)
        with self.assertLogs("configdb.status", "WARNING") as logs:
            monitor.description_changed(changed(topology(writable=True, servers=[server(writable=True)])))
            assert monitor.checking is not None
            monitor.checking.join()
        self.assertIn(
            "Cannot check whether the configuration database can be changed: not authorized on admin to execute "
            "command { connectionStatus: 1 }",
            logs.output[0],
        )
        state, reason = status.status_of(topology(servers=[server(error=error)]))
        self.assertEqual(
            (state, reason), (status.DISCONNECTED, "not authorized on admin to execute command { connectionStatus: 1 }")
        )
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, logs.output[0])

    def test_write_check_and_another_report(self):
        """The result of a check counts if the connected client reports again meanwhile, e.g. the next member."""
        status._loop = None  # pylint: disable=protected-access
        monitor = status.new_monitor()
        primary = server(writable=True)
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return "The user may not change the database."

        monitor.set_check(slow)
        monitor.description_changed(changed(topology(writable=True, servers=[primary])))
        started.wait(5)
        # The secondary of the replica set answers while the privileges are checked: the status stays as it is
        monitor.description_changed(changed(topology(writable=True, servers=[primary, server(known=True)])))
        self.assertEqual(status.get_status()["state"], status.CONNECTING)
        with self.assertLogs("configdb.status", "WARNING"):
            release.set()
            assert monitor.checking is not None
            monitor.checking.join()
        self.assertEqual(
            status.get_status(), status.make_status(status.READ_ONLY, "The user may not change the database.")
        )
        # Later reports of the connected client keep the result
        monitor.description_changed(changed(topology(writable=True, servers=[primary])))
        self.assertEqual(status.get_status()["state"], status.READ_ONLY)
