"""
The channels of the device types of Tinkerforge devices and LabNodes, read from the device libraries of the daemon.

The ``config`` map of a Tinkerforge or LabNode sensor config is keyed by the secondary id (sid) of each channel: the
daemon reads a Tinkerforge channel by the callbacks and the getter of its sid (``tinkerforge_async``) and a LabNode
channel by the function id ``sid`` (``labnode_async``, ``get_by_function_id(sid)``). The editor and the topology show
the names of the channels with the sid in brackets, e.g. "TEMPERATURE · get_temperature (0)", if the device of a config
is online and published its type (``device_type`` of the device info, see :mod:`realtime.presence`).

The table, by the slug of the collection and the device type::

    {"tinkerforge-sensors": {2113: {"name": "Temperature Bricklet 2.0",
                                    "channels": [{"sid": 0, "name": "TEMPERATURE · get_temperature"}]}},
     "labnode-sensors": {0: {"name": "PID Controller", "channels": [{"sid": -1, "name": "GET_INPUT"}, ...]}}}

A Tinkerforge device type is the ``DEVICE_IDENTIFIER`` of its class, the name of a channel its callbacks and its getter
(the method that reads it), either may be missing. A LabNode device type is a ``DeviceIdentifier``, its channels are the
getters (``GET_*``) of its function ids.
"""

import functools
import importlib
import inspect
from collections.abc import Iterable
from enum import IntEnum
from typing import Any

from labnode_async.devices import DeviceIdentifier as LabnodeIdentifier
from labnode_async.devices import FunctionID, PidFunctionID
from labnode_async.labnode import Labnode

# labnode_async does not link a device class to the enum of its function ids: the known ones are listed here. Other
# LabNodes get the function ids that all LabNodes support.
LABNODE_FUNCTION_IDS: dict[LabnodeIdentifier, type[IntEnum]] = {LabnodeIdentifier.PID: PidFunctionID}


def _registered(module_name: str, wanted: Any) -> list[Any]:
    """
    The device classes a device factory module registers: the classes it imports, that match `wanted`. The package of
    the module exports the factory instance by the same name, so the module is looked up by its name.
    """
    module = importlib.import_module(module_name)
    return [value for value in vars(module).values() if inspect.isclass(value) and wanted(value)]


def _names(members: Iterable[Any]) -> str:
    return " / ".join(member.name for member in members)


def tinkerforge_channel(sid: int, callbacks: Iterable[Any], getter: str | None) -> dict[str, Any]:
    """
    Returns
    -------
    dict
        ``{"sid": int, "name": str}``, the name is ``"<CALLBACK> / <CALLBACK> · <getter>"``, without the parts that are
        missing.
    """
    return {"sid": sid, "name": " · ".join(part for part in (_names(callbacks), getter) if part)}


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
    devices = _registered("tinkerforge_async.device_factory", lambda value: hasattr(value, "DEVICE_IDENTIFIER"))
    return {device.DEVICE_IDENTIFIER.value: tinkerforge_device_type(device) for device in devices}


def labnode_device_type(identifier: LabnodeIdentifier, device: type[Labnode] | None) -> dict[str, Any]:
    """The name and the readable function ids (the getters) of a LabNode device type, sorted by function id."""
    function_ids = LABNODE_FUNCTION_IDS.get(identifier, FunctionID)
    channels = [{"sid": member.value, "name": member.name} for member in function_ids if member.name.startswith("GET_")]
    return {
        "name": device.device_name() if device is not None else identifier.name,
        "channels": sorted(channels, key=lambda channel: -channel["sid"]),
    }


def labnode_device_types() -> dict[int, dict[str, Any]]:
    """Every device type of ``labnode_async``, by its device identifier."""
    devices = _registered(
        "labnode_async.device_factory",
        lambda value: issubclass(value, Labnode) and not inspect.isabstract(value),
    )
    classes = {device.device_identifier(): device for device in devices}
    return {
        identifier.value: labnode_device_type(identifier, classes.get(identifier)) for identifier in LabnodeIdentifier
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
