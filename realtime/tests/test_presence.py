"""Tests of the presence registry (which host of which Kraken node discovered which device)."""

import json

from django.test import SimpleTestCase

from realtime.presence import InvalidPresenceError, PresenceRegistry

NODE = "4a7c2b8e-0000-4000-8000-000000000001"
OTHER_NODE = "4a7c2b8e-0000-4000-8000-000000000002"
HOST = "11111111-2222-4333-8444-555555555555"


def status(state="online", session="s1", **extra):
    """An encoded status payload."""
    return json.dumps({"state": state, "session": session, **extra}).encode()


def device(uid=125633, session="s1", **extra):
    """An encoded device payload."""
    data = {"session": session, "driver": "tinkerforge2", "uid": uid, "device_type": "Humidity Bricklet 2.0"}
    data.update({"host_label": "Tinkerforge lab", "seen_since": 1700000000.5}, **extra)
    return json.dumps(data).encode()


def device_topic(node=NODE, host=HOST, uid=125633):
    """The topic of a device."""
    return f"kraken/nodes/{node}/hosts/{host}/devices/{uid}"


class PresenceRegistryTests(SimpleTestCase):
    """Applying the retained presence messages."""

    def setUp(self):
        self.registry = PresenceRegistry()

    def test_is_presence_topic(self):
        """Only topics below kraken/nodes/ are presence topics."""
        self.assertTrue(PresenceRegistry.is_presence_topic(f"kraken/nodes/{NODE}/status"))
        self.assertFalse(PresenceRegistry.is_presence_topic("sensors/kraken/nodes"))

    def test_device_of_online_node(self):
        """A device is present while its node is online in the same session."""
        self.registry.handle(device_topic(), device())
        self.assertEqual(self.registry.devices(), [])  # The node status is not known yet
        self.registry.handle(f"kraken/nodes/{NODE.upper()}/status", status(started=1700000000))
        self.assertEqual(
            self.registry.as_dict(),
            {
                "nodes": [{"node_id": NODE, "state": "online", "started": 1700000000.0}],
                "devices": [
                    {
                        "node_id": NODE,
                        "host_uuid": HOST,
                        "uid": 125633,
                        "driver": "tinkerforge2",
                        "device_type": "Humidity Bricklet 2.0",
                        "host_label": "Tinkerforge lab",
                        "seen_since": 1700000000.5,
                        "device_uuid": None,
                    }
                ],
            },
        )

    def test_stale_and_offline(self):
        """Devices of a previous session or of an offline node are ignored."""
        self.registry.handle(f"kraken/nodes/{NODE}/status", status(session="s2"))
        self.registry.handle(device_topic(), device(session="s1"))
        self.assertEqual(self.registry.devices(), [])
        self.registry.handle(device_topic(uid=7), device(uid=7, session="s2"))
        self.assertEqual([item.uid for item in self.registry.devices()], [7])
        self.registry.handle(f"kraken/nodes/{NODE}/status", status(state="offline", session="s2"))
        self.assertEqual(self.registry.devices(), [])
        self.assertEqual(self.registry.nodes()[0].state, "offline")
        self.assertIsNone(self.registry.nodes()[0].started)

    def test_delete_and_clear(self):
        """An empty payload deletes the retained message; clear() forgets everything."""
        self.registry.handle(f"kraken/nodes/{NODE}/status", status())
        self.registry.handle(f"kraken/nodes/{OTHER_NODE}/status", "")
        self.registry.handle(device_topic(), bytearray(device()))
        self.registry.handle(device_topic(uid=1), device(uid=1, driver=None, device_type=None, host_label=None))
        self.assertEqual(len(self.registry.devices()), 2)
        self.assertEqual(self.registry.devices()[0].driver, "")
        self.registry.handle(device_topic(uid=2), device(uid=2, device_uuid=HOST.upper()))
        self.assertEqual(self.registry.devices()[1].device_uuid, HOST)
        self.registry.handle(device_topic(uid=2), b"")
        self.registry.handle(device_topic(uid=1), b"")
        self.registry.handle(device_topic(uid=99), None)  # Deleting an unknown device is a no-op
        self.assertEqual(len(self.registry.devices()), 1)
        self.registry.handle(f"kraken/nodes/{NODE}/status", b"")
        self.assertEqual(self.registry.nodes(), [])
        self.registry.clear()
        self.assertEqual(self.registry.as_dict(), {"nodes": [], "devices": []})

    def test_invalid(self):
        """Invalid topics and payloads raise InvalidPresenceError and change nothing."""
        cases = [
            ("kraken/nodes/x/status", status()),
            (f"kraken/nodes/{NODE}/hosts/x/devices/1", device(uid=1)),
            (f"kraken/nodes/{NODE}/hosts/{HOST}/devices/abc", device()),
            (f"kraken/nodes/{NODE}/other", status()),
            (f"kraken/nodes/{NODE}/hosts/{HOST}/sensors/1", device()),
            (f"kraken/nodes/{NODE}/status", b"{"),
            (f"kraken/nodes/{NODE}/status", b"[]"),
            (f"kraken/nodes/{NODE}/status", status(state="sleeping")),
            (f"kraken/nodes/{NODE}/status", status(session="")),
            (f"kraken/nodes/{NODE}/status", status(started="yesterday")),
            (f"kraken/nodes/{NODE}/status", status(started=True)),
            (device_topic(), device(uid=1)),
            (device_topic(uid=1), device(uid=True)),
            (device_topic(), device(session=None)),
            (device_topic(), device(driver=5)),
            (device_topic(), device(seen_since=float("inf"))),
            (device_topic(), device(device_uuid="x")),
        ]
        for topic, payload in cases:
            with self.subTest(topic=topic, payload=payload), self.assertRaises(InvalidPresenceError):
                self.registry.handle(topic, payload)
        self.assertEqual(self.registry.as_dict(), {"nodes": [], "devices": []})
