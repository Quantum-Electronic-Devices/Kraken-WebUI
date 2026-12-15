"""Tests of the channel names of the device types, read from tinkerforge_async and labnode_async."""

from enum import IntEnum
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from labnode_async import PidController
from labnode_async.devices import DeviceIdentifier

from configdb import device_types as module


class CallbackID(IntEnum):
    """Callbacks of a fake Tinkerforge device."""

    VALUE = 1
    VALUE_REACHED = 2


def tinkerforge_class(**attributes):
    """A fake Tinkerforge device class."""
    return SimpleNamespace(**{"DEVICE_DISPLAY_NAME": "Fake Bricklet", "CHANNELS": (), **attributes})


class TinkerforgeTests(SimpleTestCase):
    """The Tinkerforge device types, by DEVICE_IDENTIFIER."""

    def test_library(self):
        """Every registered class is listed, each channel named by its getter, or its callbacks without a getter."""
        types = module.device_types()["tinkerforge-sensors"]
        self.assertGreater(len(types), 100)
        self.assertEqual(
            types[2113],
            {"name": "Temperature Bricklet 2.0", "channels": [{"sid": 0, "name": "get_temperature"}]},
        )
        # Ambient Light Bricklet: the getter, not its two callbacks
        self.assertEqual(types[21]["channels"][0], {"sid": 0, "name": "get_illuminance"})
        # Master Brick: no channel table, but the callbacks of its sids
        self.assertEqual(types[13]["channels"][0], {"sid": 0, "name": "USB_VOLTAGE / USB_VOLTAGE_REACHED"})
        # ESP32 Brick: no channels at all
        self.assertEqual(types[113], {"name": "ESP32 Brick", "channels": []})

    def test_channels(self):
        """CHANNELS wins over SID_TO_CALLBACK, the channels are sorted by sid, a channel without a getter is named by its
        callbacks."""
        channels = (
            SimpleNamespace(sid=1, callbacks=(CallbackID.VALUE_REACHED,), getter="get_value"),
            SimpleNamespace(sid=0, callbacks=(CallbackID.VALUE,), getter=None),
            SimpleNamespace(sid=2, callbacks=(), getter=None),
        )
        device = tinkerforge_class(CHANNELS=channels, SID_TO_CALLBACK={5: ()})
        self.assertEqual(
            module.tinkerforge_device_type(device)["channels"],
            [{"sid": 0, "name": "VALUE"}, {"sid": 1, "name": "get_value"}, {"sid": 2, "name": ""}],
        )

    def test_sid_to_callback(self):
        """Without a channel table, the sids of SID_TO_CALLBACK are the channels; without either, there are none."""
        device = tinkerforge_class(SID_TO_CALLBACK={1: (CallbackID.VALUE_REACHED,), 0: (CallbackID.VALUE,)})
        self.assertEqual(
            module.tinkerforge_device_type(device),
            {"name": "Fake Bricklet", "channels": [{"sid": 0, "name": "VALUE"}, {"sid": 1, "name": "VALUE_REACHED"}]},
        )
        self.assertEqual(module.tinkerforge_device_type(tinkerforge_class())["channels"], [])


class LabnodeTests(SimpleTestCase):
    """The LabNode device types, by DeviceIdentifier."""

    def test_library(self):
        """The PID controller offers the getters of its function ids, the sid is the (negative) function id."""
        pid = module.device_types()["labnode-sensors"][0]
        self.assertEqual(pid["name"], "PID Controller")
        self.assertEqual(pid["channels"][:2], [{"sid": -1, "name": "GET_INPUT"}, {"sid": -2, "name": "GET_KP"}])
        self.assertIn({"sid": -25, "name": "GET_BOARD_TEMPERATURE"}, pid["channels"])
        self.assertTrue(all(channel["name"].startswith("GET_") for channel in pid["channels"]))

    def test_unknown_class(self):
        """A type without a registered class is named by its identifier and gets the function ids of all LabNodes."""
        with patch.dict(module.LABNODE_FUNCTION_IDS, clear=True):
            found = module.labnode_device_type(DeviceIdentifier.PID, None)
        self.assertEqual(found["name"], "PID")
        self.assertEqual(found["channels"][0], {"sid": -28, "name": "GET_ACTIVE_CONNECTION_COUNT"})
        self.assertEqual(module.labnode_device_type(DeviceIdentifier.PID, PidController)["name"], "PID Controller")
