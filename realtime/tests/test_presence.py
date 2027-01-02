"""Tests of the presence registry (which Kraken nodes are online, which hosts they serve and the devices found)."""

import json
from typing import Any

from django.test import SimpleTestCase

from realtime.presence import Device, Host, InvalidPresenceError, NodeStatus, PresenceRegistry

NODE = "4a7c2b8e-0000-4000-8000-000000000001"
# The logs of a node, that published none
NO_LOGS = {"critical": None, "error": None, "warning": None, "info": None, "debug": None}
OTHER_NODE = "4a7c2b8e-0000-4000-8000-000000000002"
HOST = "11111111-2222-4333-8444-555555555555"
OTHER_HOST = "11111111-2222-4333-8444-666666666666"
STARTED = 1700000000.0
SENSOR = "a1a1a1a1-0000-4000-8000-000000000001"


def dev(number):
    """The uuid of a device (the id of its sensor config)."""
    return f"a1a1a1a1-0000-4000-8000-{number:012d}"


def info(started=STARTED, **extra):
    """An encoded node info payload."""
    return json.dumps(
        {"label": "Lab 1", "hostname": "lab1", "address": None, "version": "5.1.0", "started": started, **extra}
    ).encode()


def host_info(node_started=STARTED, **extra):
    """An encoded host info payload."""
    data = {"label": "Tinkerforge lab", "driver": "tinkerforge2", "address": "192.168.1.60:4223", "enabled": True}
    data.update({"started": STARTED + 1, "node_started": node_started}, **extra)
    return json.dumps(data).encode()


def device(node_started=STARTED, **extra):
    """An encoded device info payload."""
    data = {"label": "Humidity", "driver": "Humidity Bricklet 2.0", "enabled": True, "started": 1700000000.5}
    data.update({"node_started": node_started}, **extra)
    return json.dumps(data).encode()


def host_topic(node=NODE, host=HOST, kind="info"):
    """The info or online topic of a host."""
    return f"nodes/{node}/hosts/{host}/{kind}"


def device_topic(node=NODE, host=HOST, device_uuid=SENSOR, kind="info"):
    """The info or online topic of a device."""
    return f"nodes/{node}/hosts/{host}/devices/{device_uuid}/{kind}"


def node_hosts(**extra):
    """The hosts of a node with their devices, as published in a single message. `extra` changes the first device."""
    return {
        HOST: {
            "label": "Tinkerforge lab",
            "driver": "tinkerforge2",
            "address": "192.168.1.60:4223",
            "enabled": True,
            "online": True,
            "started": STARTED + 1,
            "devices": {
                SENSOR: {
                    "label": "Humidity",
                    "driver": "Humidity Bricklet 2.0",
                    "enabled": True,
                    "configured": True,
                    "online": True,
                    "uid": 125633,
                    "device_type": 283,
                    "started": 1700000000.5,
                    **extra,
                }
            },
        },
        OTHER_HOST: {
            "label": None,
            "driver": "labnode",
            "address": "192.168.1.61:4223",
            "enabled": False,
            "online": False,
            "started": STARTED + 2,
            "devices": {},
        },
    }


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


EMPTY: dict[str, list[dict]] = {"nodes": [], "hosts": [], "devices": []}


class PresenceRegistryTests(SimpleTestCase):
    """Applying the retained node messages."""

    def setUp(self):
        self.registry = PresenceRegistry()

    def online(self, node=NODE, payload=b"true"):
        """Apply the online state of a node."""
        self.registry.handle(f"nodes/{node}/online", payload)

    def found(self, device_uuid=SENSOR, node_started=STARTED, host=HOST, **extra):
        """Apply the info of a device and mark it online."""
        self.registry.handle(device_topic(host=host, device_uuid=device_uuid), device(node_started, **extra))
        self.registry.handle(device_topic(host=host, device_uuid=device_uuid, kind="online"), b"true")

    def uuids(self):
        """The uuids of the present devices."""
        return [item.device_uuid for item in self.registry.devices()]

    def test_is_presence_topic(self):
        """Only topics below nodes/ are presence topics."""
        self.assertTrue(PresenceRegistry.is_presence_topic(f"nodes/{NODE}/online"))
        self.assertFalse(PresenceRegistry.is_presence_topic("sensors/nodes/1"))

    def test_running_node(self):
        """Hosts and devices are current while their node is online and they were published by the running process."""
        self.registry.handle(host_topic(), host_info())
        self.registry.handle(host_topic(kind="online"), b"true")
        self.found()
        self.assertEqual(self.registry.as_dict(), EMPTY)  # The node status is not known yet
        self.online(NODE.upper())
        self.assertEqual((self.registry.hosts(), self.registry.devices()), ([], []))  # The info is missing
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.assertEqual(
            self.registry.as_dict(),
            {
                "nodes": [
                    {
                        "node_id": NODE,
                        "online": True,
                        "label": "Lab 1",
                        "hostname": "lab1",
                        "address": None,
                        "version": "5.1.0",
                        "started": STARTED,
                    }
                ],
                "hosts": [
                    {
                        "node_id": NODE,
                        "host_uuid": HOST,
                        "label": "Tinkerforge lab",
                        "driver": "tinkerforge2",
                        "address": "192.168.1.60:4223",
                        "enabled": True,
                        "online": True,
                        "started": STARTED + 1,
                    }
                ],
                "devices": [
                    {
                        "node_id": NODE,
                        "host_uuid": HOST,
                        "device_uuid": SENSOR,
                        "label": "Humidity",
                        "driver": "Humidity Bricklet 2.0",
                        "enabled": True,
                        "started": 1700000000.5,
                        # A daemon before these fields only publishes configured devices
                        "uid": None,
                        "configured": True,
                        "device_type": None,
                    }
                ],
            },
        )

    def test_unconfigured_device(self):
        """A device without a sensor config is published with its uid and "configured": false."""
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.registry.handle(f"nodes/{NODE}/info", info())
        payload = device(label=None, enabled=False, uid=125633, configured=False)
        self.registry.handle(device_topic(), payload)
        self.registry.handle(device_topic(kind="online"), b"true")
        (found,) = self.registry.as_dict()["devices"]
        self.assertEqual(
            (found["label"], found["enabled"], found["uid"], found["configured"]), ("", False, 125633, False)
        )
        # A configured device of a newer daemon
        self.registry.handle(device_topic(), device(uid=125633, configured=True))
        (found,) = self.registry.as_dict()["devices"]
        self.assertEqual((found["uid"], found["configured"]), (125633, True))

    def test_device_type(self):
        """The type of a Tinkerforge device or LabNode is passed on. 0 is a type, anything but an integer is ignored."""
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.registry.handle(device_topic(kind="online"), b"true")
        for value, expected in ((2113, 2113), (0, 0), (None, None), ("2113", None), (True, None), (1.5, None)):
            with self.subTest(value=value):
                self.registry.handle(device_topic(), device(device_type=value))
                (found,) = self.registry.as_dict()["devices"]
                self.assertEqual(found["device_type"], expected)

    def test_message_order(self):
        """The online state of a host or device may arrive before its info."""
        self.online()
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.registry.handle(host_topic(kind="online"), b"false")
        self.registry.handle(device_topic(kind="online"), b"true")
        self.assertEqual((self.registry.hosts(), self.registry.devices()), ([], []))
        self.registry.handle(host_topic(), host_info(enabled=None, started=None, label=None))
        self.registry.handle(device_topic(), device())
        self.assertEqual(
            self.registry.hosts(),
            [Host(NODE, HOST, STARTED, "", "tinkerforge2", "192.168.1.60:4223", None, None, online=False)],
        )
        self.assertEqual(
            self.registry.devices(),
            [Device(NODE, HOST, SENSOR, STARTED, "Humidity", "Humidity Bricklet 2.0", True, 1700000000.5)],
        )
        # A host without an online state yet
        self.registry.handle(host_topic(host=OTHER_HOST), host_info())
        self.assertEqual([host.online for host in self.registry.hosts()], [False, None])

    def test_lost_device(self):
        """A lost device is offline, its info is kept: it is not present until it is found again."""
        self.online()
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.found()
        self.found(dev(2))
        self.registry.handle(device_topic(device_uuid=dev(2), kind="online"), b"false")
        self.assertEqual(self.uuids(), [SENSOR])
        self.registry.handle(device_topic(device_uuid=dev(2), kind="online"), b"true")
        self.assertEqual(self.uuids(), [SENSOR, dev(2)])
        # Found on another host of the node: the old topics are deleted
        self.registry.handle(device_topic(device_uuid=dev(2)), b"")
        self.registry.handle(device_topic(device_uuid=dev(2), kind="online"), b"")
        self.found(dev(2), host=OTHER_HOST)
        self.assertEqual(
            [(item.host_uuid, item.device_uuid) for item in self.registry.devices()],
            [(HOST, SENSOR), (OTHER_HOST, dev(2))],
        )
        # Without the online state, a device is not present
        self.registry.handle(device_topic(device_uuid=dev(3)), device())
        self.assertEqual(len(self.registry.devices()), 2)

    def test_stale_and_offline(self):
        """Hosts and devices of a previous run or of an offline node are ignored."""
        self.online()
        self.registry.handle(f"nodes/{NODE}/info", info(started=STARTED + 60))
        self.registry.handle(host_topic(), host_info())
        self.registry.handle(host_topic(host=OTHER_HOST), host_info(node_started=STARTED + 60))
        self.found()
        self.assertEqual(self.registry.devices(), [])
        self.assertEqual([host.host_uuid for host in self.registry.hosts()], [OTHER_HOST])
        self.found(dev(7), node_started=STARTED + 60)
        self.assertEqual(self.uuids(), [dev(7)])
        self.online(payload=b"false")
        self.assertEqual((self.registry.hosts(), self.registry.devices()), ([], []))
        self.assertIs(self.registry.nodes()[0].online, False)
        # Only the info, without a label or start time
        self.registry.handle(f"nodes/{OTHER_NODE}/info", b'{"label": null}')
        self.assertEqual(self.registry.nodes()[1], NodeStatus(OTHER_NODE, None, None, None))
        self.online(OTHER_NODE)
        self.registry.handle(device_topic(node=OTHER_NODE), device())
        self.registry.handle(device_topic(node=OTHER_NODE, kind="online"), b"true")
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
        self.registry.handle(host_topic(), bytearray(host_info()))
        self.registry.handle(host_topic(host=OTHER_HOST.upper()), host_info(driver=None, address=None))
        self.registry.handle(device_topic(), bytearray(device()))
        self.registry.handle(device_topic(kind="online"), bytearray(b"true"))
        self.found(dev(2), driver=None, label=None, enabled=None)
        self.found(dev(3).upper())
        self.assertEqual(self.uuids(), [SENSOR, dev(2), dev(3)])
        self.assertEqual(self.registry.devices()[1].driver, "")
        self.assertEqual(self.registry.hosts()[1].host_uuid, OTHER_HOST)
        self.assertEqual((self.registry.hosts()[1].driver, self.registry.hosts()[1].address), ("", ""))
        # The host is no longer served: both topics are deleted
        self.registry.handle(host_topic(host=OTHER_HOST), b"")
        self.registry.handle(host_topic(host=OTHER_HOST, kind="online"), b"")
        self.registry.handle(device_topic(device_uuid=dev(2)), b"")
        self.registry.handle(device_topic(device_uuid=dev(99)), None)  # Deleting an unknown device is a no-op
        self.registry.handle(device_topic(device_uuid=dev(99), kind="online"), None)
        self.assertEqual(self.uuids(), [SENSOR, dev(3)])
        self.assertEqual([host.host_uuid for host in self.registry.hosts()], [HOST])
        for topic in (
            f"nodes/{NODE}/other",
            f"nodes/{NODE}/statistics/uptime",
            f"nodes/{NODE}/hosts/{HOST}/sensors/1",
            f"nodes/{NODE}/hosts/{HOST}/other",
            f"nodes/{NODE}/hosts/{HOST}/devices/{SENSOR}",  # The topic of older daemons
            f"nodes/{NODE}/hosts/{HOST}/devices/{SENSOR}/other",
            f"nodes/{NODE}/hosts/{HOST}/sensors/{SENSOR}/info",
            "nodes/announce",
            "nodes/x",
        ):
            self.registry.handle(topic, b"anything")
        self.assertEqual(len(self.registry.nodes()), 1)
        self.online(payload=b"")
        self.registry.handle(f"nodes/{NODE}/info", b"")
        self.assertEqual(self.registry.nodes(), [])
        self.found()
        self.registry.handle(host_topic(kind="online"), b"true")
        self.registry.clear()
        self.assertEqual(self.registry.as_dict(), EMPTY)
        self.assertEqual(self.registry.logs(NODE), NO_LOGS)
        # pylint: disable=protected-access
        registry = self.registry
        self.assertEqual([registry._hosts, registry._host_online, registry._devices, registry._device_online], [{}] * 4)

    def test_invalid(self):
        """Invalid topics and payloads raise InvalidPresenceError and change nothing."""
        cases = [
            ("nodes/x/online", b"true"),
            (f"nodes/{NODE}/online", b"{"),
            (f"nodes/{NODE}/online", b'"yes"'),
            (f"nodes/{NODE}/info", b"[]"),
            (f"nodes/{NODE}/info", info(started="yesterday")),
            (f"nodes/{NODE}/info", info(started=True)),
            (f"nodes/{NODE}/info", info(label=5)),
            (f"nodes/{NODE}/info", info(hostname=["lab1"])),
            (f"nodes/{NODE}/info", info(address=192)),
            (f"nodes/{NODE}/hosts/x/info", host_info()),
            (f"nodes/x/hosts/{HOST}/online", b"true"),
            (host_topic(kind="online"), b"1"),
            (host_topic(), b"true"),
            (host_topic(), host_info(node_started=None)),
            (host_topic(), host_info(node_started="now")),
            (host_topic(), host_info(started=float("nan"))),
            (host_topic(), host_info(enabled="yes")),
            (host_topic(), host_info(label=1)),
            (f"nodes/{NODE}/hosts/x/devices/{SENSOR}/info", device()),
            (f"nodes/{NODE}/hosts/{HOST}/devices/125633/online", b"true"),  # The uid is not the device uuid
            (device_topic(kind="online"), b"null-ish"),
            (device_topic(kind="online"), b'{"online": true}'),
            (device_topic(), device(node_started=None)),
            (device_topic(), device(node_started=True)),
            (device_topic(), device(driver=5)),
            (device_topic(), device(enabled=1)),
            (device_topic(), device(started=float("inf"))),
            (device_topic(), device(uid="125633")),
            (device_topic(), device(uid=-1)),
            (device_topic(), device(uid=True)),
            (device_topic(), device(uid=1.5)),
            (device_topic(), device(configured="no")),
            ("nodes/x/logs/error", logs()),
            (f"nodes/{NODE}/logs/error", b"{}"),
            (f"nodes/{NODE}/logs/error", logs("error")),
            (f"nodes/{NODE}/logs/critical", logs(log_entry(), log_entry(timestamp=None))),
            (f"nodes/{NODE}/logs/warning", logs(log_entry(message=5))),
            (f"nodes/{NODE}/logs/debug", logs(log_entry(exception=["Traceback"]))),
            # Numbers and nesting that Python refuses to read
            (f"nodes/{NODE}/info", info(started=10**400)),  # Too large for a float
            (host_topic(), host_info(node_started=10**400)),
            (f"nodes/{NODE}/logs/error", logs(log_entry(timestamp=10**400))),
            (f"nodes/{NODE}/info", b'{"started": ' + b"1" * 5000 + b"}"),  # More digits than int() converts
            (f"nodes/{NODE}/logs/error", b"[" * 200_000),  # Nested deeper than the JSON decoder goes
        ]
        for topic, payload in cases:
            with self.subTest(topic=topic, payload=payload), self.assertRaises(InvalidPresenceError):
                self.registry.handle(topic, payload)
        self.assertEqual(self.registry.as_dict(), EMPTY)
        self.assertEqual(self.registry.logs(NODE), NO_LOGS)

    def test_logs(self):
        """The last log entries of a node are kept per node and level, also while it is offline."""
        self.assertEqual(self.registry.logs(NODE), NO_LOGS)
        warning = log_entry(level="WARNING", logger="kraken", message="Slow", exception=None, extra="ignored")
        self.registry.handle(f"nodes/{NODE}/logs/error", logs(log_entry(), log_entry(timestamp=STARTED + 1)))
        self.registry.handle(f"nodes/{NODE.upper()}/logs/warning", logs(warning))
        self.registry.handle(f"nodes/{NODE}/logs/info", logs())
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/error", logs())
        # Unknown lists, e.g. of older daemon versions, are ignored
        self.registry.handle(f"nodes/{NODE}/logs/errors", b"anything")
        self.registry.handle(f"nodes/{NODE}/logs/trace", b"anything")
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
            NO_LOGS
            | {"error": [log_entry(), log_entry(timestamp=STARTED + 1)], "warning": [expected_warning], "info": []},
        )
        self.assertEqual(self.registry.logs(OTHER_NODE), NO_LOGS | {"error": []})
        # Missing texts are empty
        self.registry.handle(f"nodes/{NODE}/logs/error", logs({"timestamp": 5}))
        self.assertEqual(
            self.registry.logs(NODE)["error"],
            [{"timestamp": 5.0, "level": "", "logger": "", "message": "", "exception": None}],
        )
        # An empty payload deletes the list, clear() forgets all lists
        self.registry.handle(f"nodes/{NODE}/logs/error", b"")
        self.assertEqual(self.registry.logs(NODE), NO_LOGS | {"warning": [expected_warning], "info": []})
        self.registry.clear()
        self.assertEqual(self.registry.logs(NODE), NO_LOGS)
        # The logs are not part of the node list
        self.assertEqual(self.registry.as_dict()["nodes"], [])


class NodeHostsTests(SimpleTestCase):
    """The hosts of a node and their devices in a single message."""

    def setUp(self):
        self.changes: list[str] = []
        self.registry = PresenceRegistry(on_change=self.changes.append)
        self.publish(node_hosts())
        self.registry.handle(f"nodes/{NODE}/online", b"true")

    def publish(self, data, node=NODE):
        """Apply the message of a node."""
        self.registry.handle(f"nodes/{node}/hosts", json.dumps(data).encode())

    def test_hosts_and_devices(self):
        """The hosts and devices are those of the message."""
        self.assertEqual(
            self.registry.hosts(),
            [
                Host(
                    NODE,
                    HOST,
                    None,
                    "Tinkerforge lab",
                    "tinkerforge2",
                    "192.168.1.60:4223",
                    True,
                    STARTED + 1,
                    online=True,
                ),
                Host(NODE, OTHER_HOST, None, "", "labnode", "192.168.1.61:4223", False, STARTED + 2, online=False),
            ],
        )
        self.assertEqual(
            self.registry.devices(),
            [
                Device(
                    NODE,
                    HOST,
                    SENSOR,
                    None,
                    "Humidity",
                    "Humidity Bricklet 2.0",
                    True,
                    1700000000.5,
                    uid=125633,
                    device_type=283,
                )
            ],
        )

    def test_lost_and_removed(self):
        """A lost device is not present. A host that is not in the next message is gone with its devices."""
        self.publish(node_hosts(online=False))
        self.assertEqual((len(self.registry.hosts()), self.registry.devices()), (2, []))
        self.publish({OTHER_HOST: node_hosts()[OTHER_HOST]})
        self.assertEqual([host.host_uuid for host in self.registry.hosts()], [OTHER_HOST])

    def test_stopped_node(self):
        """The hosts and devices are gone when the node is offline or its message was deleted, e.g. by its last will."""
        self.registry.handle(f"nodes/{NODE}/online", b"false")
        self.assertEqual((self.registry.hosts(), self.registry.devices()), ([], []))
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.assertEqual(len(self.registry.hosts()), 2)
        self.registry.handle(f"nodes/{NODE}/hosts", b"")
        self.assertEqual((self.registry.hosts(), self.registry.devices()), ([], []))

    def test_updated_node(self):
        """
        The messages an older daemon left behind are ignored after the update. A node that still runs an older daemon is
        shown as well.
        """
        for node, node_started in ((NODE, STARTED), (OTHER_NODE, STARTED + 60)):
            self.registry.handle(f"nodes/{node}/info", info(started=STARTED + 60))
            self.registry.handle(host_topic(node=node, host=SENSOR), host_info(node_started=node_started))
            self.registry.handle(device_topic(node=node, device_uuid=dev(2)), device(node_started=node_started))
            self.registry.handle(device_topic(node=node, device_uuid=dev(2), kind="online"), b"true")
        self.registry.handle(f"nodes/{OTHER_NODE}/online", b"true")
        self.assertEqual(
            [(host.node_id, host.host_uuid) for host in self.registry.hosts()],
            [(NODE, HOST), (NODE, OTHER_HOST), (OTHER_NODE, SENSOR)],
        )
        self.assertEqual(
            [(item.node_id, item.device_uuid) for item in self.registry.devices()],
            [(NODE, SENSOR), (OTHER_NODE, dev(2))],
        )

    def test_invalid(self):
        """An invalid message raises InvalidPresenceError and changes nothing."""
        before = self.registry.as_dict()
        host = node_hosts()[HOST]
        cases: list[Any] = [
            [],
            {HOST: None},
            {"x": host},
            {HOST: host | {"label": 1}},
            {HOST: host | {"online": "yes"}},
            {HOST: host | {"devices": None}},
            {HOST: host | {"devices": {SENSOR: True}}},
            {HOST: host | {"devices": {"125633": host["devices"][SENSOR]}}},
            node_hosts(online=1),
            node_hosts(uid=-1),
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(InvalidPresenceError):
                self.publish(data)
        with self.assertRaises(InvalidPresenceError):
            self.publish({}, node="x")
        self.assertEqual(self.registry.as_dict(), before)

    def test_changes(self):
        """A message that changes what is shown changes the devices stream; repeats do not."""
        self.changes.clear()
        for data in (node_hosts(), node_hosts(label="New"), node_hosts(label="New"), node_hosts(online=False)):
            self.publish(data)
        self.assertEqual(self.changes, ["devices"] * 2)
        self.registry.handle(f"nodes/{NODE}/online", b"")
        self.changes.clear()
        self.registry.clear()
        self.assertEqual(self.changes, ["devices"])
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.assertEqual(self.registry.hosts(), [])


class PresenceChangeTests(SimpleTestCase):
    """The registry reports the streams that changed, see realtime.events."""

    def setUp(self):
        self.changes: list[str] = []
        self.registry = PresenceRegistry(on_change=self.changes.append)

    def take(self):
        """Return and forget the reported changes."""
        changes, self.changes[:] = list(self.changes), []
        return changes

    def test_devices_and_nodes(self):
        """The online state and the info of nodes, hosts and devices change the devices stream; repeats do not."""
        for _ in range(2):
            self.registry.handle(f"nodes/{NODE}/online", b"true")
            self.registry.handle(f"nodes/{NODE}/online", b"false")
        self.assertEqual(self.take(), ["devices"] * 4)
        self.registry.handle(f"nodes/{NODE}/online", b"false")
        for topic, payload in (
            (f"nodes/{NODE}/info", info()),
            (host_topic(), host_info()),
            (host_topic(kind="online"), b"true"),
            (device_topic(), device()),
            (device_topic(kind="online"), b"true"),
        ):
            self.registry.handle(topic, payload)
            self.registry.handle(topic, payload)
        self.assertEqual(self.take(), ["devices"] * 5)
        self.registry.handle(device_topic(), device(label="Other"))
        self.registry.handle(host_topic(kind="online"), b"false")
        for topic in (
            device_topic(),
            device_topic(kind="online"),
            host_topic(),
            host_topic(kind="online"),
            f"nodes/{NODE}/info",
            f"nodes/{NODE}/online",
        ):
            self.registry.handle(topic, b"")
            self.registry.handle(topic, b"")
        self.assertEqual(self.take(), ["devices"] * 8)
        with self.assertRaises(InvalidPresenceError):
            self.registry.handle(f"nodes/{NODE}/online", b"1")
        self.registry.handle(f"nodes/{NODE}/unknown", b"1")
        self.registry.handle(f"nodes/{NODE}/logs/errors", b"1")
        self.assertEqual(self.take(), [])

    def test_logs(self):
        """The logs change the stream of their node."""
        self.registry.handle(f"nodes/{NODE.upper()}/logs/error", logs(log_entry()))
        self.registry.handle(f"nodes/{NODE}/logs/error", logs(log_entry()))
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/warning", logs())
        self.assertEqual(self.take(), [f"logs:{NODE}", f"logs:{OTHER_NODE}"])
        self.registry.handle(f"nodes/{NODE}/logs/error", b"")
        self.registry.handle(f"nodes/{NODE}/logs/error", b"")
        self.assertEqual(self.take(), [f"logs:{NODE}"])
        with self.assertRaises(InvalidPresenceError):
            self.registry.handle(f"nodes/{NODE}/logs/error", b"{}")
        self.assertEqual(self.take(), [])

    def test_clear(self):
        """Clearing reports the devices and the logs of every node that had logs, if anything was known."""
        self.registry.clear()
        self.assertEqual(self.take(), [])
        self.registry.handle(f"nodes/{OTHER_NODE}/logs/error", logs())
        self.registry.handle(f"nodes/{NODE}/logs/error", logs())
        self.registry.handle(f"nodes/{NODE}/logs/warning", logs())
        self.take()
        self.registry.clear()
        self.assertEqual(self.take(), [f"logs:{NODE}", f"logs:{OTHER_NODE}"])
        for topic, payload in (
            (f"nodes/{NODE}/online", b"true"),
            (f"nodes/{NODE}/info", info()),
            (host_topic(), host_info()),
            (host_topic(kind="online"), b"true"),
            (device_topic(), device()),
            (device_topic(kind="online"), b"true"),
        ):
            with self.subTest(topic=topic):
                self.registry.handle(topic, payload)
                self.take()
                self.registry.clear()
                self.assertEqual(self.take(), ["devices"])

    def test_without_callback(self):
        """Without a callback, changes are just applied."""
        registry = PresenceRegistry()
        registry.handle(f"nodes/{NODE}/online", b"true")
        self.assertEqual(registry.nodes()[0].online, True)
