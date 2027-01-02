"""
Track which Kraken nodes are online, which hosts they serve and which device each host found, as published by the
daemon.

Tinkerforge bricklets and APQ LabNodes are not linked to a host in the configuration database: the daemon finds them on
every host of their driver. Each node with a node id therefore publishes retained MQTT messages (``node_id`` is the UUID
of the node, ``host_uuid`` the id of the host config, ``device_uuid`` the id of the sensor config of a device, not its
uid, because the uid can be changed). Devices without a sensor config and generic sensors are published as well. All
timestamps are Unix timestamps.

``nodes/<node_id>/online``
    ``true`` while the node is connected, ``false`` after it stopped (also its last will).
``nodes/<node_id>/info``
    ``{"label": str, "hostname": str, "address": str | null, "version": str, "started": <timestamp>}``, ``started``
    is the start of the node.
``nodes/<node_id>/hosts``
    The hosts the node serves and the devices they found::

        {"<host_uuid>": {"label": str, "driver": str, "address": str, "enabled": bool, "online": bool,
            "started": <timestamp>, "devices": {"<device_uuid>": {"label": str | null, "driver": str, "enabled": bool,
            "configured": bool, "online": bool, "uid": int | null, "device_type": int | null,
            "started": <timestamp>}}}}

    The message is published again after every change. It is deleted, when the node stops (also its last will).

    Host: ``driver`` is the driver of the transport, ``online`` is true while the transport is connected, ``started``
    the time the node started to serve the host (it does not change, when the host connects or disconnects).

    Device: ``driver`` is its type, e.g. "Humidity Bricklet 2.0" for a Tinkerforge device, the full ``*IDN?`` reply of a
    SCPI instrument or the name of its driver. ``online`` is true while the host sees the device. A device lost by an
    error becomes false. ``started`` is the time the device was found. ``uid`` is the uid of a Tinkerforge device, which
    its sensor config refers to (null for other devices). ``configured`` is false for a device without a sensor config:
    a LabNode is published by its own uuid, the id its config will have, a Tinkerforge device by ``uuid5(<namespace>,
    "tinkerforge:<uid>")``. ``device_type`` is the numeric type of a Tinkerforge device (the ``DEVICE_IDENTIFIER`` of
    its class in tinkerforge_async) or a LabNode (its ``DeviceIdentifier`` in labnode_async), null for other devices.
    It names the channels of the device, see :mod:`configdb.device_types`.
``nodes/<node_id>/logs/<level>``
    The last log entries of the node per log level (``critical``, ``error``, ``warning``, ``info`` and ``debug``), a
    JSON list, the oldest entry first:
    ``[{"timestamp": <timestamp>, "level": str, "logger": str, "message": str, "exception": str | null}]``. The node
    publishes the levels it logs, so ``info`` and ``debug`` depend on its log level. The lists are kept, while the node
    is offline, because they tell what went wrong. An empty payload deletes the list.

An empty payload deletes a retained message.

Older daemons publish each host and each device on its own, with the same fields except for ``online``:

- ``nodes/<node_id>/hosts/<host_uuid>/info`` and ``.../online``
- ``nodes/<node_id>/hosts/<host_uuid>/devices/<device_uuid>/info`` and ``.../online``

Their infos also have ``node_started``, the ``started`` of the info of the node that published them, because a node that
crashes cannot delete these messages. Such a host or device is only current while its node is online and both are
equal, i.e. it was published by the running process. ``uid``, ``device_type`` and ``configured`` may be missing (then
the device is configured).

Other topics below ``nodes/`` (e.g. ``statistics/...``) are ignored.

Some brokers, e.g. RabbitMQ, do not deliver retained messages to subscriptions with wildcards. After subscribing, the
listener therefore publishes a message to ``nodes/announce`` (:data:`ANNOUNCE_TOPIC`): every running node then publishes
its online state, its info, its hosts, its devices and its logs again.
"""

from __future__ import annotations

import json
from collections.abc import Callable, ItemsView
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from realtime import events
from realtime.hub import is_finite_number

# All presence topics start with this prefix. The listener always subscribes to PRESENCE_TOPIC_FILTER.
PRESENCE_TOPIC_PREFIX = "nodes/"
PRESENCE_TOPIC_FILTER = "nodes/#"
# The log levels of the node logs, the most severe first: nodes/<node_id>/logs/<level>
LOG_KINDS = ("critical", "error", "warning", "info", "debug")
# Publishing to this topic asks the nodes to publish their status, their hosts and their devices again
ANNOUNCE_TOPIC = "nodes/announce"


class InvalidPresenceError(ValueError):
    """Raised if a presence message cannot be parsed."""


@dataclass(frozen=True, slots=True)
class NodeStatus:  # pylint: disable=too-many-instance-attributes
    """What a Kraken node published about itself. None if it was not (yet) received."""

    node_id: str
    online: bool | None
    label: str | None
    started: float | None
    hostname: str | None = None
    address: str | None = None
    version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON-encodable representation."""
        return {
            "node_id": self.node_id,
            "online": self.online,
            "label": self.label,
            "hostname": self.hostname,
            "address": self.address,
            "version": self.version,
            "started": self.started,
        }


@dataclass(frozen=True, slots=True)
class Host:  # pylint: disable=too-many-instance-attributes
    """A host a Kraken node serves."""

    node_id: str
    host_uuid: str
    node_started: float | None  # Only published by older daemons
    label: str
    driver: str
    address: str
    enabled: bool | None
    started: float | None
    online: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            The JSON-encodable representation (without ``node_started``). ``online`` is True while the transport of
            the host is connected, None if it was not received (yet).
        """
        return {
            "node_id": self.node_id,
            "host_uuid": self.host_uuid,
            "label": self.label,
            "driver": self.driver,
            "address": self.address,
            "enabled": self.enabled,
            "online": self.online,
            "started": self.started,
        }


@dataclass(frozen=True, slots=True)
class Device:  # pylint: disable=too-many-instance-attributes
    """A device a host of a Kraken node found. Its online state is kept by the registry, see devices()."""

    node_id: str
    host_uuid: str
    device_uuid: str
    node_started: float | None  # Only published by older daemons
    label: str
    driver: str
    enabled: bool | None
    started: float | None
    uid: int | None = None  # The uid of a Tinkerforge device, which its sensor config refers to
    configured: bool = True  # False if the device has no sensor config yet
    device_type: int | None = None  # The type of a Tinkerforge device or LabNode, see configdb.device_types

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            The JSON-encodable representation (without ``node_started``). ``started`` is the time the device was
            found, ``uid`` the uid of a Tinkerforge device, ``configured`` false if the device has no sensor config
            yet and ``device_type`` the type of a Tinkerforge device or LabNode (None if unknown).
        """
        return {
            "node_id": self.node_id,
            "host_uuid": self.host_uuid,
            "device_uuid": self.device_uuid,
            "label": self.label,
            "driver": self.driver,
            "enabled": self.enabled,
            "started": self.started,
            "uid": self.uid,
            "configured": self.configured,
            "device_type": self.device_type,
        }


def _uuid(value: str, what: str) -> str:
    """Normalize a UUID from a topic level, raise InvalidPresenceError if it is not one."""
    try:
        return str(UUID(value))
    except ValueError:
        raise InvalidPresenceError(f"The {what} {value!r} is not a UUID.") from None


def _text(payload: dict[str, Any], key: str) -> str:
    """An optional string field of a payload. Missing or null is returned as an empty string."""
    value = payload.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidPresenceError(f"'{key}' must be a string.")
    return value


def _timestamp(payload: dict[str, Any], key: str, *, required: bool = False) -> float | None:
    """A Unix timestamp field of a payload."""
    value = payload.get(key)
    if value is None and not required:
        return None
    if not is_finite_number(value):
        raise InvalidPresenceError(f"'{key}' must be a Unix timestamp.")
    return float(value)


def _flag(payload: dict[str, Any], key: str) -> bool | None:
    """An optional boolean field of a payload. Missing or null is returned as None."""
    value = payload.get(key)
    if value is not None and not isinstance(value, bool):
        raise InvalidPresenceError(f"'{key}' must be true or false.")
    return value


def _uid(payload: dict[str, Any], key: str) -> int | None:
    """An optional unsigned integer field of a payload, e.g. the uid of a Tinkerforge device. Missing or null: None."""
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidPresenceError(f"'{key}' must be an unsigned integer.")
    return value


def _device_type(payload: dict[str, Any]) -> int | None:
    """
    The type of a device. Older daemons do not publish it and only the types of the device libraries are of use, so
    anything but an integer is ignored instead of rejecting the device. 0 is a valid type (a LabNode PID controller).
    """
    value = payload.get("device_type")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _online(data: Any) -> bool | None:
    """Validate a decoded online state: true, false or None for a deleted message."""
    if data is not None and not isinstance(data, bool):
        raise InvalidPresenceError("The online state must be true or false.")
    return data


def _log_entry(entry: Any) -> dict[str, Any]:
    """Validate an entry of a node log list and return it with only the known fields."""
    if not isinstance(entry, dict):
        raise InvalidPresenceError("A log entry must be a JSON object.")
    exception = entry.get("exception")
    if exception is not None and not isinstance(exception, str):
        raise InvalidPresenceError("'exception' must be a string or null.")
    return {
        "timestamp": _timestamp(entry, "timestamp", required=True),
        "level": _text(entry, "level"),
        "logger": _text(entry, "logger"),
        "message": _text(entry, "message"),
        "exception": exception,
    }


def _decode(payload: Any) -> Any:
    """Decode a JSON payload. Returns None for an empty payload (a deleted retained message)."""
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", errors="replace")
    if payload is None or payload == "":
        return None
    try:
        return json.loads(payload)
    except (TypeError, ValueError, RecursionError) as exc:  # RecursionError: lists nested too deeply
        raise InvalidPresenceError(f"The payload is not valid JSON: {exc}") from None


def _object(payload: Any) -> dict[str, Any] | None:
    """Decode a JSON object payload. Returns None for an empty payload."""
    data = _decode(payload)
    if data is not None and not isinstance(data, dict):
        raise InvalidPresenceError("The payload must be a JSON object.")
    return data


def _node_started(data: dict[str, Any]) -> float | None:
    """The start of the node, that published the info of a host or a device. Older daemons only."""
    return _timestamp(data, "node_started", required=True)


def _children(data: Any) -> ItemsView[str, dict[str, Any]]:
    """The hosts of a node or the devices of a host by their uuid."""
    if not isinstance(data, dict) or not all(isinstance(child, dict) for child in data.values()):
        raise InvalidPresenceError("The hosts and devices must be JSON objects by their uuid.")
    return data.items()


# The key of a host: (node id, host uuid); of a device: (node id, host uuid, device uuid)
HostKey = tuple[str, str]
DeviceKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class NodeHosts:
    """The hosts a node serves and the devices they see, as published in a single message."""

    hosts: list[Host]
    devices: list[Device]


class PresenceRegistry:  # pylint: disable=too-many-instance-attributes
    """
    The status of the Kraken nodes, their hosts and the devices the hosts found, built from the retained messages.

    Parameters
    ----------
    on_change: callable or None, default=None
        Called with the name of the stream that changed (see :mod:`realtime.events`): ``devices`` if the online state
        or the info of a node, a host or a device changed, ``logs:<node_id>`` if the logs of a node changed. Messages
        that repeat the known state, e.g. when the nodes announce themselves again, are no change.
    """

    def __init__(self, on_change: Callable[[str], None] | None = None) -> None:
        self._online: dict[str, bool] = {}
        self._info: dict[str, dict[str, Any]] = {}
        self._node_hosts: dict[str, NodeHosts] = {}
        # Older daemons: The info and the online state arrive as separate messages in any order, so both are kept on
        # their own.
        self._hosts: dict[HostKey, Host] = {}
        self._host_online: dict[HostKey, bool] = {}
        self._devices: dict[DeviceKey, Device] = {}
        self._device_online: dict[DeviceKey, bool] = {}
        self._logs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._on_change = on_change

    def _changed(self, stream: str) -> None:
        """Report a change to the on_change callback."""
        if self._on_change is not None:
            self._on_change(stream)

    @staticmethod
    def is_presence_topic(topic: str) -> bool:
        """Return True if the topic belongs to the node messages and must not be treated as sensor data."""
        return topic.startswith(PRESENCE_TOPIC_PREFIX)

    def clear(self) -> None:
        """Forget everything, e.g. before the retained messages are received again after a reconnect."""
        devices_changed = bool(
            self._online
            or self._info
            or self._node_hosts
            or self._hosts
            or self._host_online
            or self._devices
            or self._device_online
        )
        logs_changed = sorted({node_id for node_id, _kind in self._logs})
        self._online.clear()
        self._info.clear()
        self._node_hosts.clear()
        self._hosts.clear()
        self._host_online.clear()
        self._devices.clear()
        self._device_online.clear()
        self._logs.clear()
        if devices_changed:
            self._changed(events.DEVICES)
        for node_id in logs_changed:
            self._changed(events.logs_stream(node_id))

    def handle(self, topic: str, payload: Any) -> None:
        """
        Apply a message of a topic below ``nodes/``. Unknown topics are ignored.

        Parameters
        ----------
        topic: str
            The MQTT topic, see :meth:`is_presence_topic`.
        payload: Any
            The payload: JSON bytes or str. Empty if the retained message was deleted.

        Raises
        ------
        InvalidPresenceError
            If the topic or payload is invalid. The registry is not changed.
        """
        levels = topic[len(PRESENCE_TOPIC_PREFIX) :].split("/")
        if len(levels) == 3 and levels[1] == "logs" and levels[2] in LOG_KINDS:
            node_id = _uuid(levels[0], "node id")
            if self._handle_logs(node_id, levels[2], _decode(payload)):
                self._changed(events.logs_stream(node_id))
        elif self._handle_status(levels, payload):
            self._changed(events.DEVICES)

    def _handle_status(self, levels: list[str], payload: Any) -> bool:
        """Apply a message of a node, host or device topic. Returns True if it changed the registry."""
        store: dict[Any, Any]
        key: Any
        value: Any
        if len(levels) == 2 and levels[1] in ("info", "online"):
            key = _uuid(levels[0], "node id")
            if levels[1] == "online":
                store, value = self._online, _online(_decode(payload))
            else:
                store, value = self._info, self._node_info(_object(payload))
        elif len(levels) == 2 and levels[1] == "hosts":
            key = _uuid(levels[0], "node id")
            store, value = self._node_hosts, self._hosts_of_node(key, _object(payload))
        elif len(levels) == 4 and levels[1] == "hosts" and levels[3] in ("info", "online"):
            key = (_uuid(levels[0], "node id"), _uuid(levels[2], "host uuid"))
            if levels[3] == "online":
                store, value = self._host_online, _online(_decode(payload))
            else:
                data = _object(payload)
                store = self._hosts
                value = None if data is None else self._host(key, data, _node_started(data))
        elif len(levels) == 6 and levels[1] == "hosts" and levels[3] == "devices" and levels[5] in ("info", "online"):
            key = (_uuid(levels[0], "node id"), _uuid(levels[2], "host uuid"), _uuid(levels[4], "device uuid"))
            if levels[5] == "online":
                store, value = self._device_online, _online(_decode(payload))
            else:
                data = _object(payload)
                store = self._devices
                value = None if data is None else self._device(key, data, _node_started(data))
        else:
            return False
        return self._set(store, key, value)

    # The handlers return True if the message changed the registry.

    @staticmethod
    def _set(store: dict[Any, Any], key: Any, value: Any) -> bool:
        """Store a value, or delete it if it is None (a deleted retained message). Returns True if that changed it."""
        if value is None:
            return store.pop(key, None) is not None
        if store.get(key) == value:
            return False
        store[key] = value
        return True

    @staticmethod
    def _node_info(data: dict[str, Any] | None) -> dict[str, Any] | None:
        if data is None:
            return None
        return {
            "label": _text(data, "label") or None,
            "hostname": _text(data, "hostname") or None,
            "address": _text(data, "address") or None,
            "version": _text(data, "version") or None,
            "started": _timestamp(data, "started"),
        }

    def _handle_logs(self, node_id: str, kind: str, data: Any) -> bool:
        if data is not None and not isinstance(data, list):
            raise InvalidPresenceError("The logs must be a JSON list.")
        return self._set(self._logs, (node_id, kind), None if data is None else [_log_entry(entry) for entry in data])

    def _hosts_of_node(self, node_id: str, data: dict[str, Any] | None) -> NodeHosts | None:
        """Parse the hosts of a node with their devices. Only the devices, that are online, are kept."""
        if data is None:
            return None
        hosts, devices = [], []
        for host_uuid, host in _children(data):
            host_key = (node_id, _uuid(host_uuid, "host uuid"))
            hosts.append(replace(self._host(host_key, host), online=_flag(host, "online")))
            for device_uuid, device in _children(host.get("devices")):
                if _flag(device, "online"):
                    devices.append(self._device((*host_key, _uuid(device_uuid, "device uuid")), device))
        return NodeHosts(hosts, devices)

    @staticmethod
    def _host(key: HostKey, data: dict[str, Any], node_started: float | None = None) -> Host:
        return Host(
            node_id=key[0],
            host_uuid=key[1],
            node_started=node_started,
            label=_text(data, "label"),
            driver=_text(data, "driver"),
            address=_text(data, "address"),
            enabled=_flag(data, "enabled"),
            started=_timestamp(data, "started"),
        )

    @staticmethod
    def _device(key: DeviceKey, data: dict[str, Any], node_started: float | None = None) -> Device:
        return Device(
            node_id=key[0],
            host_uuid=key[1],
            device_uuid=key[2],
            node_started=node_started,
            label=_text(data, "label"),
            driver=_text(data, "driver"),
            enabled=_flag(data, "enabled"),
            started=_timestamp(data, "started"),
            uid=_uid(data, "uid"),
            # Older daemons only publish configured devices
            configured=_flag(data, "configured") is not False,
            device_type=_device_type(data),
        )

    def nodes(self) -> list[NodeStatus]:
        """
        Returns
        -------
        list of NodeStatus
            Every node that published its online state or info, sorted by node id.
        """
        return [
            NodeStatus(node_id, self._online.get(node_id), **self._info.get(node_id, {"label": None, "started": None}))
            for node_id in sorted(self._online.keys() | self._info.keys())
        ]

    def _running(self) -> dict[str, float]:
        """The start time of every node that is online, by node id."""
        return {node.node_id: node.started for node in self.nodes() if node.online and node.started is not None}

    def hosts(self) -> list[Host]:
        """
        Returns
        -------
        list of Host
            The hosts the running process of an online node serves, with their online state (None if it was not
            received yet). Sorted by node and host uuid.
        """
        running = self._running()
        hosts = [
            replace(host, online=self._host_online.get(key))
            for key, host in self._hosts.items()
            if running.get(key[0]) == host.node_started
        ]
        for node_id, node in self._node_hosts.items():
            if self._online.get(node_id):
                hosts.extend(node.hosts)
        return sorted(hosts, key=lambda host: (host.node_id, host.host_uuid))

    def devices(self) -> list[Device]:
        """
        Returns
        -------
        list of Device
            The devices currently present: published as online by the running process of a node that is online.
            Lost devices, whose info is kept while they are offline, are left out. Sorted by node, host and device
            uuid.
        """
        running = self._running()
        devices = [
            device
            for key, device in self._devices.items()
            if running.get(key[0]) == device.node_started and self._device_online.get(key) is True
        ]
        for node_id, node in self._node_hosts.items():
            if self._online.get(node_id):
                devices.extend(node.devices)
        return sorted(devices, key=lambda device: (device.node_id, device.host_uuid, device.device_uuid))

    def logs(self, node_id: str) -> dict[str, list[dict[str, Any]] | None]:
        """
        Parameters
        ----------
        node_id: str
            The id of a node (a UUID).

        Returns
        -------
        dict
            ``{"critical": [...], "error": [...], "warning": [...], "info": [...], "debug": [...]}``, the last log
            entries the node published per level, the oldest first. A list is None, if the node did not publish it
            (yet).
        """
        node_id = str(UUID(node_id))
        return {kind: self._logs.get((node_id, kind)) for kind in LOG_KINDS}

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            ``{"nodes": [NodeStatus.as_dict()], "hosts": [Host.as_dict()], "devices": [Device.as_dict()]}``,
            JSON-encodable, see :meth:`nodes`, :meth:`hosts` and :meth:`devices`.
        """
        return {
            "nodes": [node.as_dict() for node in self.nodes()],
            "hosts": [host.as_dict() for host in self.hosts()],
            "devices": [device.as_dict() for device in self.devices()],
        }
