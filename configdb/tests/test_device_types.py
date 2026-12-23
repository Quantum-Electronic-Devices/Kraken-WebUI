"""Tests of the channel names and functions of the device types, read from tinkerforge_async and labnode_async."""

from __future__ import annotations

from enum import Enum, IntEnum
from types import SimpleNamespace

from django.test import SimpleTestCase
from labnode_async import PidController
from labnode_async.devices import DeviceIdentifier

from configdb import device_types as module


class CallbackID(IntEnum):
    """Callbacks of a fake Tinkerforge device."""

    VALUE = 1
    VALUE_REACHED = 2


class Mode(Enum):
    """An option of a fake device."""

    FAST = "f"


class FakeDevice:  # pylint: disable=missing-function-docstring,unused-argument  # Only the signatures matter
    """A fake device class: the public coroutine methods are its functions."""

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def set_mode(self, mode: Mode | str = Mode.FAST, *, response_expected: bool = True) -> None: ...

    async def get_value(self, sid: int) -> None: ...

    async def is_enabled(self) -> None: ...

    async def read_uid(self) -> None: ...

    async def reset(self) -> None: ...

    async def write_firmware(self, data: bytes) -> None: ...

    async def write_line(self, line: int, text: str) -> None: ...

    async def _private(self) -> None: ...

    def sync_method(self) -> None: ...


def tinkerforge_class(**attributes):
    """A fake Tinkerforge device class."""
    return SimpleNamespace(**{"DEVICE_DISPLAY_NAME": "Fake Bricklet", "CHANNELS": (), **attributes})


class FunctionTests(SimpleTestCase):
    """The functions of a device class, that on_connect can call."""

    def test_device_functions(self):
        """
        The public coroutine methods, that configure the device, sorted by name, the signature without self: no readers,
        no connection, firmware or UID functions and no reset.
        """
        self.assertEqual(
            module.device_functions(FakeDevice),
            [
                {"name": "set_mode", "signature": "(mode: Mode | str = Mode.FAST, *, response_expected: bool = True)"},
                {"name": "write_line", "signature": "(line: int, text: str)"},
            ],
        )

    def test_signature(self):
        """Annotations that are not postponed are shown as well, defaults other than enums by their repr."""

        def evaluated(self, count: int = 2, name="a"):  # pylint: disable=unused-argument
            """A method with evaluated annotations."""

        evaluated.__annotations__["count"] = int
        self.assertEqual(module.signature(evaluated), "(count: int = 2, name='a')")


class TinkerforgeTests(SimpleTestCase):
    """The Tinkerforge device types, by DEVICE_IDENTIFIER."""

    def test_library(self):
        """Every registered class is listed, each channel named by its getter, or its callbacks without a getter."""
        types = module.device_types()["tinkerforge-sensors"]
        self.assertGreater(len(types), 100)
        temperature = types[2113]
        self.assertEqual(temperature["name"], "Temperature Bricklet 2.0")
        self.assertEqual(temperature["channels"], [{"sid": 0, "name": "get_temperature"}])
        self.assertIn(
            {
                "name": "set_status_led_config",
                "signature": "(*, config: LedConfig | int = LedConfig.SHOW_STATUS, response_expected: bool = False)",
            },
            temperature["functions"],
        )
        names = [function["name"] for function in temperature["functions"]]
        self.assertEqual(names, sorted(names))
        for left_out in (
            "connect",
            "disconnect",
            "reset",
            "get_temperature",
            "read_uid",
            "write_uid",
            "write_firmware",
        ):
            self.assertNotIn(left_out, names)
        # Ambient Light Bricklet: the getter, not its two callbacks
        self.assertEqual(types[21]["channels"][0], {"sid": 0, "name": "get_illuminance"})
        # Master Brick: no channel table, but the callbacks of its sids
        self.assertEqual(types[13]["channels"][0], {"sid": 0, "name": "USB_VOLTAGE / USB_VOLTAGE_REACHED"})
        # ESP32 Brick: no channels at all
        self.assertEqual(types[113]["channels"], [])

    def test_channels(self):
        """
        CHANNELS wins over SID_TO_CALLBACK, the channels are sorted by sid, a channel without a getter is named by its
        callbacks.
        """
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
            {
                "name": "Fake Bricklet",
                "channels": [{"sid": 0, "name": "VALUE"}, {"sid": 1, "name": "VALUE_REACHED"}],
                "functions": [],
            },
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
        self.assertIn({"name": "set_kp", "signature": "(*, kp: int, config_id: int = 0)"}, pid["functions"])

    def test_unknown_class(self):
        """A type without a registered class is named by its identifier and gets the function ids of all LabNodes."""
        found = module.labnode_device_type(DeviceIdentifier.PID, None)
        self.assertEqual(found["name"], "PID")
        self.assertEqual(found["channels"][0], {"sid": -28, "name": "GET_ACTIVE_CONNECTION_COUNT"})
        self.assertEqual(found["functions"], [])
        self.assertEqual(module.labnode_device_type(DeviceIdentifier.PID, PidController)["name"], "PID Controller")
