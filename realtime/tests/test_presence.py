"""Tests of the presence registry (which Kraken nodes are online and which host of a node discovered which device)."""

import json

from django.test import SimpleTestCase

from realtime.presence import InvalidPresenceError, NodeStatus, PresenceRegistry

NODE = "4a7c2b8e-0000-4000-8000-000000000001"
OTHER_NODE = "4a7c2b8e-0000-4000-8000-000000000002"
HOST = "11111111-2222-4333-8444-555555555555"
STARTED = 1700000000.0
SENSOR = "a1a1a1a1-0000-4000-8000-000000000001"


def dev(number):
    """The uuid of a device (the id of its sensor config)."""
    return f"a1a1a1a1-0000-4000-8000-{number:012d}"


def info(started=STARTED, **extra):
    """An encoded info payload."""
    return json.dumps(
        {"name": "Lab 1", "hostname": "lab1", "address": None, "version": "5.1.0", "started": started, **extra}
    ).encode()


def device(uid=125633, started=STARTED, **extra):
    """An encoded device payload."""
    data = {"started": started, "driver": "tinkerforge2", "uid": uid, "device_type": "Humidity Bricklet 2.0"}
    data.update({"host_label": "Tinkerforge lab", "seen_since": 1700000000.5}, **extra)
    return json.dumps(data).encode()


def device_topic(node=NODE, host=HOST, device_uuid=SENSOR):
    """The topic of a device."""
    return f"nodes/{node}/hosts/{host}/devices/{device_uuid}"


def log_entry(**extra):
    """A log entry as published by the daemon."""
    return {
        "timestamp": STARTED,
        "level": "ERROR",
        "logger": "managers",
        "message": "Unexpected error",
        "exception": "Traceback (most recent call last): ...",
        **extra,
    }


def logs(*entries):
    """An encoded list of log entries."""
    return json.dumps(list(entries)).encode()


class PresenceRegistryTests(SimpleTestCase):
    """Applying the retained node messages."""

    def setUp(self):
        self.registry = PresenceRegistry()

    def online(self, node=NODE, payload=b"true"):
        """Apply the online state of a node."""
        self.registry.handle(f"nodes/{node}/online", payload)

    def test_is_presence_topic(self):
        """Only topics below nodes/ are presence topics."""
        self.assertTrue(PresenceRegistry.is_presence_topic(f"nodes/{NODE}/online"))
        self.assertFalse(PresenceRegistry.is_presence_topic("sensors/nodes/1"))

    def test_device_of_running_node(self):
        """A device is present while its node is online and it was published by the running process."""
        self.registry.handle(device_topic(), device())
        self.assertEqual(self.registry.devices(), [])  # The node status is not known yet
        self.online(NODE.upper())
        self.assertEqual(self.registry.devices(), [])  # The info is missing
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.assertEqual(
            self.registry.as_dict(),
            {
                "nodes": [
                    {
                        "node_id": NODE,
                        "online": True,
                        "name": "Lab 1",
                        "hostname": "lab1",
                        "address": None,
                        "version": "5.1.0",
                        "started": STARTED,
                    }
                ],
                "devices": [
                    {
                        "node_id": NODE,
                        "host_uuid": HOST,
                        "device_uuid": SENSOR,
                        "uid": 125633,
                        "driver": "tinkerforge2",
                        "device_type": "Humidity Bricklet 2.0",
                        "host_label": "Tinkerforge lab",
                        "seen_since": 1700000000.5,
                    }
                ],
            },
        )

    def test_stale_and_offline(self):
        """Devices of a previous run or of an offline node are ignored."""
        self.online()
        self.registry.handle(f"nodes/{NODE}/info", info(started=STARTED + 60))
        self.registry.handle(device_topic(), device())
        self.assertEqual(self.registry.devices(), [])
        self.registry.handle(device_topic(device_uuid=dev(7)), device(uid=7, started=STARTED + 60))
        self.assertEqual([item.uid for item in self.registry.devices()], [7])
        self.online(payload=b"false")
        self.assertEqual(self.registry.devices(), [])
        self.assertIs(self.registry.nodes()[0].online, False)
        # Only the info, without a name or start time
        self.registry.handle(f"nodes/{OTHER_NODE}/info", b'{"name": null}')
        self.assertEqual(self.registry.nodes()[1], NodeStatus(OTHER_NODE, None, None, None))
        self.registry.handle(device_topic(node=OTHER_NODE), device())
        self.assertEqual(self.registry.devices(), [])

    def test_hostname_and_address(self):
        """The hostname and the address are shown in the web interface instead of the node id."""
        self.registry.handle(f"nodes/{NODE}/info", info(address="192.168.1.23"))
        self.assertEqual(
            self.registry.nodes(),
            [NodeStatus(NODE, None, "Lab 1", STARTED, hostname="lab1", address="192.168.1.23", version="5.1.0")],
        )

    def test_delete_clear_and_unknown(self):
        """An empty payload deletes the retained message; clear() forgets everything; unknown topics are ignored."""
        self.online()
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.online(OTHER_NODE, "")
        self.registry.handle(f"nodes/{OTHER_NODE}/info", None)
        self.registry.handle(device_topic(), bytearray(device()))
        self.registry.handle(
            device_topic(device_uuid=dev(2)), device(uid=1, driver=None, device_type=None, host_label=None)
        )
        self.registry.handle(device_topic(device_uuid=dev(3).upper()), device(uid=None))
        self.assertEqual([item.uid for item in self.registry.devices()], [125633, 1, None])
        self.assertEqual(self.registry.devices()[1].driver, "")
        self.assertEqual(self.registry.devices()[2].device_uuid, dev(3))
        self.registry.handle(device_topic(device_uuid=dev(2)), b"")
        self.registry.handle(device_topic(device_uuid=dev(99)), None)  # Deleting an unknown device is a no-op
        self.assertEqual(len(self.registry.devices()), 2)
        for topic in (f"nodes/{NODE}/other", f"nodes/{NODE}/hosts/{HOST}/sensors/1", "nodes/x"):
            self.registry.handle(topic, b"anything")
        self.assertEqual(len(self.registry.nodes()), 1)
        self.online(payload=b"")
        self.registry.handle(f"nodes/{NODE}/info", b"")
        self.assertEqual(self.registry.nodes(), [])
        self.registry.handle(device_topic(), device())
        self.registry.clear()
        self.assertEqual(self.registry.as_dict(), {"nodes": [], "devices": []})
        self.assertEqual(self.registry.logs(NODE), {"errors": None, "warnings": None})
        self.assertEqual(self.registry._devices, {})  # pylint: disable=protected-access

    def test_invalid(self):
        """Invalid topics and payloads raise InvalidPresenceError and change nothing."""
        cases = [
            ("nodes/x/online", b"true"),
            (f"nodes/{NODE}/online", b"{"),
            (f"nodes/{NODE}/online", b'"yes"'),
            (f"nodes/{NODE}/info", b"[]"),
            (f"nodes/{NODE}/info", info(started="yesterday")),
            (f"nodes/{NODE}/info", info(started=True)),
            (f"nodes/{NODE}/info", info(name=5)),
            (f"nodes/{NODE}/info", info(hostname=["lab1"])),
            (f"nodes/{NODE}/info", info(address=192)),
            (f"nodes/{NODE}/hosts/x/devices/{SENSOR}", device()),
            (f"nodes/{NODE}/hosts/{HOST}/devices/125633", device()),  # The uid is not the device uuid
            (device_topic(), device(uid=True)),
            (device_topic(), device(uid="125633")),
            (device_topic(), device(started=None)),
            (device_topic(), device(driver=5)),
            (device_topic(), device(seen_since=float("inf"))),
            ("nodes/x/logs/errors", logs()),
            (f"nodes/{NODE}/logs/errors", b"{}"),
            (f"nodes/{NODE}/logs/errors", logs("error")),
            (f"nodes/{NODE}/logs/errors", logs(log_entry(), log_entry(timestamp=None))),
            (f"nodes/{NODE}/logs/warnings", logs(log_entry(message=5))),
            (f"nodes/{NODE}/logs/warnings", logs(log_entry(exception=["Traceback"]))),
        ]
        for topic, payload in cases:
            with self.subTest(topic=topic, payload=payload), self.assertRaises(InvalidPresenceError):
                self.registry.handle(topic, payload)
        self.assertEqual(self.registry.as_dict(), {"nodes": [], "devices": []})
        self.assertEqual(self.registry.logs(NODE), {"errors": None, "warnings": None})

    def test_logs(self):
        """The last errors and warnings of a node are kept per node, also while it is offline."""
        self.assertEqual(self.registry.logs(NODE), {"errors": None, "warnings": None})
        warning = log_entry(level="WARNING", logger="kraken", message="Slow", exception=None, extra="ignored")
        self.registry.handle(f"nodes/{NODE}/logs/errors", logs(log_entry(), log_entry(timestamp=STARTED + 1)))
        self.registry.handle(f"nodes/{NODE.upper()}/logs/warnings", logs(warning))
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/errors", logs())
        self.registry.handle(f"nodes/{NODE}/logs/debug", b"anything")  # Unknown lists are ignored
        self.online(payload=b"false")
        expected_warning = {
            "timestamp": STARTED,
            "level": "WARNING",
            "logger": "kraken",
            "message": "Slow",
            "exception": None,
        }
        self.assertEqual(
            self.registry.logs(NODE.upper()),
            {"errors": [log_entry(), log_entry(timestamp=STARTED + 1)], "warnings": [expected_warning]},
        )
        self.assertEqual(self.registry.logs(OTHER_NODE), {"errors": [], "warnings": None})
        # Missing texts are empty
        self.registry.handle(f"nodes/{NODE}/logs/errors", logs({"timestamp": 5}))
        self.assertEqual(
            self.registry.logs(NODE)["errors"],
            [{"timestamp": 5.0, "level": "", "logger": "", "message": "", "exception": None}],
        )
        # An empty payload deletes the list, clear() forgets all lists
        self.registry.handle(f"nodes/{NODE}/logs/errors", b"")
        self.assertEqual(self.registry.logs(NODE), {"errors": None, "warnings": [expected_warning]})
        self.registry.clear()
        self.assertEqual(self.registry.logs(NODE), {"errors": None, "warnings": None})
        # The logs are not part of the node list
        self.assertEqual(self.registry.as_dict()["nodes"], [])


class PresenceChangeTests(SimpleTestCase):
    """The registry reports the streams that changed, see realtime.events."""

    def setUp(self):
        self.changes = []
        self.registry = PresenceRegistry(on_change=self.changes.append)

    def take(self):
        """Return and forget the reported changes."""
        changes, self.changes[:] = list(self.changes), []
        return changes

    def test_devices_and_nodes(self):
        """The online state, the info and the devices change the devices stream; repeated messages do not."""
        for _ in range(2):
            self.registry.handle(f"nodes/{NODE}/online", b"true")
            self.registry.handle(f"nodes/{NODE}/online", b"false")
        self.assertEqual(self.take(), ["devices"] * 4)
        self.registry.handle(f"nodes/{NODE}/online", b"false")
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.registry.handle(device_topic(), device())
        self.registry.handle(device_topic(), device())
        self.assertEqual(self.take(), ["devices", "devices"])
        self.registry.handle(device_topic(), device(uid=1))
        self.registry.handle(device_topic(), b"")
        self.registry.handle(device_topic(), b"")
        self.registry.handle(f"nodes/{NODE}/info", b"")
        self.registry.handle(f"nodes/{NODE}/info", b"")
        self.registry.handle(f"nodes/{NODE}/online", b"")
        self.registry.handle(f"nodes/{NODE}/online", b"")
        self.assertEqual(self.take(), ["devices"] * 4)
        with self.assertRaises(InvalidPresenceError):
            self.registry.handle(f"nodes/{NODE}/online", b"1")
        self.registry.handle(f"nodes/{NODE}/unknown", b"1")
        self.assertEqual(self.take(), [])

    def test_logs(self):
        """The logs change the stream of their node."""
        self.registry.handle(f"nodes/{NODE.upper()}/logs/errors", logs(log_entry()))
        self.registry.handle(f"nodes/{NODE}/logs/errors", logs(log_entry()))
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/warnings", logs())
        self.assertEqual(self.take(), [f"logs:{NODE}", f"logs:{OTHER_NODE}"])
        self.registry.handle(f"nodes/{NODE}/logs/errors", b"")
        self.registry.handle(f"nodes/{NODE}/logs/errors", b"")
        self.assertEqual(self.take(), [f"logs:{NODE}"])
        with self.assertRaises(InvalidPresenceError):
            self.registry.handle(f"nodes/{NODE}/logs/errors", b"{}")
        self.assertEqual(self.take(), [])

    def test_clear(self):
        """Clearing reports the devices and the logs of every node that had logs, if anything was known."""
        self.registry.clear()
        self.assertEqual(self.take(), [])
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/errors", logs())
        self.registry.handle(f"nodes/{NODE}/logs/errors", logs())
        self.registry.handle(f"nodes/{NODE}/logs/warnings", logs())
        self.take()
        self.registry.clear()
        self.assertEqual(self.take(), [f"logs:{NODE}", f"logs:{OTHER_NODE}"])
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.take()
        self.registry.clear()
        self.assertEqual(self.take(), ["devices"])

    def test_without_callback(self):
        """Without a callback, changes are just applied."""
        registry = PresenceRegistry()
        registry.handle(f"nodes/{NODE}/online", b"true")
        self.assertEqual(registry.nodes()[0].online, True)
