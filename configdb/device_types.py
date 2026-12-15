"""
The channels of the device types of Tinkerforge devices and LabNodes, read from the device libraries of the daemon.

The ``config`` map of a Tinkerforge or LabNode sensor config is keyed by the secondary id (sid) of each channel: the
daemon reads a Tinkerforge channel by the callbacks and the getter of its sid (``tinkerforge_async``) and a LabNode
channel by the function id ``sid`` (``labnode_async``, ``get_by_function_id(sid)``). The editor and the topology show
the names of the channels with the sid in brackets, e.g. "get_temperature (0)", if the device of a config
is online and published its type (``device_type`` of the device info, see :mod:`realtime.presence`).

The table, by the slug of the collection and the device type::

    {"tinkerforge-sensors": {2113: {"name": "Temperature Bricklet 2.0",
                                    "channels": [{"sid": 0, "name": "get_temperature"}]}},
     "labnode-sensors": {0: {"name": "PID Controller", "channels": [{"sid": -1, "name": "GET_INPUT"}, ...]}}}

A Tinkerforge device type is the ``DEVICE_IDENTIFIER`` of its class, the name of a channel its getter (the method that
reads it), or its callbacks if it has no getter. A LabNode device type is a ``DeviceIdentifier``, its channels are the
getters (``GET_*``) of its function ids.
"""

import functools
from collections.abc import Iterable
from typing import Any

from labnode_async.device_factory import device_factory as labnode_factory
from labnode_async.devices import DeviceIdentifier as LabnodeIdentifier
from labnode_async.labnode import Labnode
from tinkerforge_async.device_factory import device_factory as tinkerforge_factory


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
    The name and the channels of a Tinkerforge device class. The channel table (``CHANNELS``) has the getters, devices
    without it may still list the callbacks of their sids (``SID_TO_CALLBACK``).
    """
    if device.CHANNELS:
        channels = [tinkerforge_channel(item.sid, item.callbacks, item.getter) for item in device.CHANNELS]
    else:
        sid_to_callback = getattr(device, "SID_TO_CALLBACK", None) or {}
        channels = [tinkerforge_channel(sid, callbacks, None) for sid, callbacks in sid_to_callback.items()]
    return {"name": device.DEVICE_DISPLAY_NAME, "channels": sorted(channels, key=lambda channel: channel["sid"])}


def tinkerforge_device_types() -> dict[int, dict[str, Any]]:
    """Every device type of ``tinkerforge_async``, by its device identifier."""
    devices = tinkerforge_factory.devices
    return {identifier.value: tinkerforge_device_type(device) for identifier, device in devices.items()}


def labnode_device_type(identifier: LabnodeIdentifier, device: type[Labnode] | None) -> dict[str, Any]:
    """
    The name and the readable function ids (the getters) of a LabNode device type, sorted by function id. A type
    without a registered class gets the function ids that all LabNodes support.
    """
    function_ids = (device or Labnode).function_ids()
    channels = [{"sid": member.value, "name": member.name} for member in function_ids if member.name.startswith("GET_")]
    return {
        "name": device.device_name() if device is not None else identifier.name,
        "channels": sorted(channels, key=lambda channel: -channel["sid"]),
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
        The device types with their channels by the slug of the collection, see the module docstring. Read from the
        libraries once.
    """
    return {"tinkerforge-sensors": tinkerforge_device_types(), "labnode-sensors": labnode_device_types()}
