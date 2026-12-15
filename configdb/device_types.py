"""
The channels and functions of the device types of Tinkerforge devices and LabNodes, read from the device libraries of
the daemon.

The ``config`` map of a Tinkerforge or LabNode sensor config is keyed by the secondary id (sid) of each channel: the
daemon reads a Tinkerforge channel by the callbacks and the getter of its sid (``tinkerforge_async``) and a LabNode
channel by the function id ``sid`` (``labnode_async``, ``get_by_function_id(sid)``). The editor and the topology show
the names of the channels with the sid in brackets, e.g. "get_temperature (0)", if the device of a config
is online and published its type (``device_type`` of the device info, see :mod:`realtime.presence`).

The daemon calls the functions of ``on_connect`` (``{"function": "set_status_led_config", "args": [...], ...}``) on the
device object of the library: ``functions`` lists the public coroutine methods of its class with their parameters, so
that the editor can offer them.

The table, by the slug of the collection and the device type::

    {"tinkerforge-sensors": {2113: {"name": "Temperature Bricklet 2.0",
                                    "channels": [{"sid": 0, "name": "get_temperature"}],
                                    "functions": [{"name": "set_heater_configuration", "signature": "(...)"}, ...]}},
     "labnode-sensors": {0: {"name": "PID Controller", "channels": [{"sid": -1, "name": "GET_INPUT"}, ...],
                             "functions": [{"name": "reset_settings", "signature": "()"}, ...]}}}

A Tinkerforge device type is the ``DEVICE_IDENTIFIER`` of its class, the name of a channel its getter (the method that
reads it), or its callbacks if it has no getter. A LabNode device type is a ``DeviceIdentifier``, its channels are the
getters (``GET_*``) of its function ids.
"""

import functools
import inspect
from collections.abc import Iterable
from enum import Enum
from typing import Any

from labnode_async.device_factory import device_factory as labnode_factory
from labnode_async.devices import DeviceIdentifier as LabnodeIdentifier
from labnode_async.labnode import Labnode
from tinkerforge_async.device_factory import device_factory as tinkerforge_factory

# The functions that on_connect does not offer: the connection is managed by the daemon, the firmware, the bootloader
# and the UID are not configured when a device connects, and reset() restarts the device it just configured.
NOT_ON_CONNECT = frozenset(
    {
        "connect",
        "disconnect",
        "reset",
        "set_bootloader_mode",
        "set_write_firmware_pointer",
        "write_firmware",
        "write_uid",
    }
)
# The readers: the daemon discards what an on_connect function returns, so they would only read the device.
READER_PREFIXES = ("get_", "is_", "read_")


class _Text(str):
    """A text that is shown as it is in a signature: an annotation without quotes, a default without the value."""

    __slots__ = ()

    def __repr__(self) -> str:
        return str(self)


def _parameter(parameter: inspect.Parameter) -> inspect.Parameter:
    """A parameter with its annotation (a string, the libraries postpone them) and an enum default shown as code."""
    annotation = parameter.annotation
    if isinstance(annotation, str):
        parameter = parameter.replace(annotation=_Text(annotation))
    if isinstance(parameter.default, Enum):
        default = parameter.default
        parameter = parameter.replace(default=_Text(f"{type(default).__name__}.{default.name}"))
    return parameter


def signature(function: Any) -> str:
    """
    Returns
    -------
    str
        The parameters of a method without ``self`` and the return annotation, e.g.
        ``"(config: LedConfig | int = LedConfig.SHOW_STATUS, response_expected: bool = False)"``.
    """
    found = inspect.signature(function)
    parameters = [_parameter(parameter) for parameter in list(found.parameters.values())[1:]]
    return str(found.replace(parameters=parameters, return_annotation=inspect.Signature.empty))


def device_functions(device: Any) -> list[dict[str, str]]:
    """
    Returns
    -------
    list of dict
        ``[{"name": str, "signature": str}]``, the public coroutine methods of a device class, that configure the
        device, sorted by name: the functions that ``on_connect`` offers. Readers (``get_*``, ``is_*``, ``read_*``) and
        the functions of ``NOT_ON_CONNECT`` are left out; the editor still accepts any name.
    """
    return [
        {"name": name, "signature": signature(function)}
        for name, function in inspect.getmembers(device, inspect.iscoroutinefunction)
        if not name.startswith(("_", *READER_PREFIXES)) and name not in NOT_ON_CONNECT
    ]


def _names(members: Iterable[Any]) -> str:
    return " / ".join(member.name for member in members)


def tinkerforge_channel(sid: int, callbacks: Iterable[Any], getter: str | None) -> dict[str, Any]:
    """
    Returns
    -------
    dict
        ``{"sid": int, "name": str}``, the name is the getter, e.g. ``"get_temperature"``, or, for a channel without a
        getter, its callbacks: ``"<CALLBACK> / <CALLBACK>"``.
    """
    return {"sid": sid, "name": getter or _names(callbacks)}


def tinkerforge_device_type(device: Any) -> dict[str, Any]:
    """
    The name, the channels and the functions of a Tinkerforge device class. The channel table (``CHANNELS``) has the
    getters, devices without it may still list the callbacks of their sids (``SID_TO_CALLBACK``).
    """
    if device.CHANNELS:
        channels = [tinkerforge_channel(item.sid, item.callbacks, item.getter) for item in device.CHANNELS]
    else:
        sid_to_callback = getattr(device, "SID_TO_CALLBACK", None) or {}
        channels = [tinkerforge_channel(sid, callbacks, None) for sid, callbacks in sid_to_callback.items()]
    return {
        "name": device.DEVICE_DISPLAY_NAME,
        "channels": sorted(channels, key=lambda channel: channel["sid"]),
        "functions": device_functions(device),
    }


def tinkerforge_device_types() -> dict[int, dict[str, Any]]:
    """Every device type of ``tinkerforge_async``, by its device identifier."""
    devices = tinkerforge_factory.devices
    return {identifier.value: tinkerforge_device_type(device) for identifier, device in devices.items()}


def labnode_device_type(identifier: LabnodeIdentifier, device: type[Labnode] | None) -> dict[str, Any]:
    """
    The name, the readable function ids (the getters, sorted by function id) and the functions of a LabNode device
    type. A type without a registered class gets the function ids that all LabNodes support, but no functions: the
    daemon has no class to call them on.
    """
    function_ids = (device or Labnode).function_ids()
    channels = [{"sid": member.value, "name": member.name} for member in function_ids if member.name.startswith("GET_")]
    return {
        "name": device.device_name() if device is not None else identifier.name,
        "channels": sorted(channels, key=lambda channel: -channel["sid"]),
        "functions": device_functions(device) if device is not None else [],
    }


def labnode_device_types() -> dict[int, dict[str, Any]]:
    """Every device type of ``labnode_async``, by its device identifier."""
    return {
        identifier.value: labnode_device_type(identifier, labnode_factory.devices.get(identifier))
        for identifier in LabnodeIdentifier
    }


@functools.cache
def device_types() -> dict[str, dict[int, dict[str, Any]]]:
    """
    Returns
    -------
    dict
        The device types with their channels and functions by the slug of the collection, see the module docstring.
        Read from the libraries once.
    """
    return {"tinkerforge-sensors": tinkerforge_device_types(), "labnode-sensors": labnode_device_types()}
