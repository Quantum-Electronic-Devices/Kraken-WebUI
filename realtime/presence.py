"""
Track which Kraken nodes are online and which host of a node discovered which device, as published by the daemon.

Tinkerforge bricklets and APQ LabNodes are not linked to a host in the configuration database: the daemon finds them on
every host of their driver. Each node with a node id therefore publishes retained MQTT messages (``node_id`` is the UUID
of the node). Generic sensors are published as well, while their host is connected; they have no uid:

``nodes/<node_id>/online``
    ``true`` while the node is connected, ``false`` after it stopped (also its last will).
``nodes/<node_id>/info``
    ``{"name": str, "hostname": str, "address": str | null, "version": str, "started": <Unix timestamp>}``.
``nodes/<node_id>/hosts/<host_uuid>/devices/<device_uuid>``
    ``{"started": <timestamp>, "driver": str, "uid": int, "device_type": str, "host_label": str,
    "seen_since": <timestamp>}`` while the host sees the device. ``device_uuid`` is the id of the sensor config of the
    device, not its uid, because the uid can be changed. ``uid`` is informational only. An empty payload deletes the
    retained message when the device is gone.
``nodes/<node_id>/logs/errors`` and ``nodes/<node_id>/logs/warnings``
    The last errors and the last warnings of the node, a JSON list, the oldest entry first:
    ``[{"timestamp": <timestamp>, "level": str, "logger": str, "message": str, "exception": str | null}]``. The lists
    are kept, while the node is offline, because they tell what went wrong. An empty payload deletes the list.

A node that crashes cannot delete its device messages. A device is therefore only current while its node is online and
its ``started`` equals the ``started`` of the node's info, i.e. it was published by the running process. Other topics
below ``nodes/`` are ignored.

Some brokers, e.g. RabbitMQ, do not deliver retained messages to subscriptions with wildcards. After subscribing, the
listener therefore publishes a message to ``nodes/announce`` (:data:`ANNOUNCE_TOPIC`): every running node then publishes
its online state, its info, its devices and its logs again.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from realtime import events

# All presence topics start with this prefix. The listener always subscribes to PRESENCE_TOPIC_FILTER.
PRESENCE_TOPIC_PREFIX = "nodes/"
PRESENCE_TOPIC_FILTER = "nodes/#"
# The kinds of node logs: nodes/<node_id>/logs/<kind>
LOG_KINDS = ("errors", "warnings")
# Publishing to this topic asks the nodes to publish their status and their devices again
ANNOUNCE_TOPIC = "nodes/announce"


class InvalidPresenceError(ValueError):
    """Raised if a presence message cannot be parsed."""


@dataclass(frozen=True, slots=True)
class NodeStatus:  # pylint: disable=too-many-instance-attributes
    """What a Kraken node published about itself. None if it was not (yet) received."""

    node_id: str
    online: bool | None
    name: str | None
    started: float | None
    hostname: str | None = None
    address: str | None = None
    version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            The JSON-encodable representation.
        """
        return {
            "node_id": self.node_id,
            "online": self.online,
            "name": self.name,
            "hostname": self.hostname,
            "address": self.address,
            "version": self.version,
            "started": self.started,
        }


@dataclass(frozen=True, slots=True)
class Device:  # pylint: disable=too-many-instance-attributes
    """A device a host of a Kraken node reported as present."""

    node_id: str
    host_uuid: str
    device_uuid: str
    uid: int | None
    started: float
    driver: str
    device_type: str
    host_label: str
    seen_since: float | None

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            The JSON-encodable representation (without ``started``).
        """
        return {
            "node_id": self.node_id,
            "host_uuid": self.host_uuid,
            "device_uuid": self.device_uuid,
            "uid": self.uid,
            "driver": self.driver,
            "device_type": self.device_type,
            "host_label": self.host_label,
            "seen_since": self.seen_since,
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
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidPresenceError(f"'{key}' must be a Unix timestamp.")
    return float(value)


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
    except (TypeError, ValueError) as exc:
        raise InvalidPresenceError(f"The payload is not valid JSON: {exc}") from None


def _object(payload: Any) -> dict[str, Any] | None:
    """Decode a JSON object payload. Returns None for an empty payload."""
    data = _decode(payload)
    if data is not None and not isinstance(data, dict):
        raise InvalidPresenceError("The payload must be a JSON object.")
    return data


def _store(mapping: dict[Any, Any], key: Any, value: Any) -> bool:
    """Set ``mapping[key]`` to ``value``, or remove the key if ``value`` is None. Returns True if that changed it."""
    if value is None:
        return mapping.pop(key, None) is not None
    if mapping.get(key) == value:
        return False
    mapping[key] = value
    return True


class PresenceRegistry:
    """
    The status of the Kraken nodes and the devices their hosts discovered, built from the retained messages.

    Parameters
    ----------
    on_change: callable or None, default=None
        Called with the name of the stream that changed (see :mod:`realtime.events`): ``devices`` if the online state
        or the info of a node or a device changed, ``logs:<node_id>`` if the logs of a node changed. Messages that
        repeat the known state, e.g. when the nodes announce themselves again, are no change.
    """

    def __init__(self, on_change: Callable[[str], None] | None = None) -> None:
        self._online: dict[str, bool] = {}
        self._info: dict[str, dict[str, Any]] = {}
        self._devices: dict[tuple[str, str, str], Device] = {}
        self._logs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._on_change = on_change

    def _changed(self, stream: str) -> None:
        """Report a change to the on_change callback."""
        if self._on_change is not None:
            self._on_change(stream)

    @staticmethod
    def is_presence_topic(topic: str) -> bool:
        """
        Parameters
        ----------
        topic: str
            An MQTT topic.

        Returns
        -------
        bool
            True if the topic belongs to the node messages and must not be treated as sensor data.
        """
        return topic.startswith(PRESENCE_TOPIC_PREFIX)

    def clear(self) -> None:
        """Forget everything, e.g. before the retained messages are received again after a reconnect."""
        devices_changed = bool(self._online or self._info or self._devices)
        logs_changed = sorted({node_id for node_id, _kind in self._logs})
        self._online.clear()
        self._info.clear()
        self._devices.clear()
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
        if len(levels) == 2 and levels[1] == "online":
            if self._handle_online(_uuid(levels[0], "node id"), _decode(payload)):
                self._changed(events.DEVICES)
        elif len(levels) == 2 and levels[1] == "info":
            if self._handle_info(_uuid(levels[0], "node id"), _object(payload)):
                self._changed(events.DEVICES)
        elif len(levels) == 3 and levels[1] == "logs" and levels[2] in LOG_KINDS:
            node_id = _uuid(levels[0], "node id")
            if self._handle_logs(node_id, levels[2], _decode(payload)):
                self._changed(events.logs_stream(node_id))
        elif len(levels) == 5 and levels[1] == "hosts" and levels[3] == "devices":
            node_id, host_uuid = _uuid(levels[0], "node id"), _uuid(levels[2], "host uuid")
            if self._handle_device(node_id, host_uuid, _uuid(levels[4], "device uuid"), _object(payload)):
                self._changed(events.DEVICES)

    # The handlers return True if the message changed the registry.

    def _handle_online(self, node_id: str, data: Any) -> bool:
        if data is not None and not isinstance(data, bool):
            raise InvalidPresenceError("The online state must be true or false.")
        return _store(self._online, node_id, data)

    def _handle_info(self, node_id: str, data: dict[str, Any] | None) -> bool:
        if data is None:
            return _store(self._info, node_id, None)
        return _store(
            self._info,
            node_id,
            {
                "name": _text(data, "name") or None,
                "hostname": _text(data, "hostname") or None,
                "address": _text(data, "address") or None,
                "version": _text(data, "version") or None,
                "started": _timestamp(data, "started"),
            },
        )

    def _handle_logs(self, node_id: str, kind: str, data: Any) -> bool:
        if data is not None and not isinstance(data, list):
            raise InvalidPresenceError("The logs must be a JSON list.")
        return _store(self._logs, (node_id, kind), None if data is None else [_log_entry(entry) for entry in data])

    def _handle_device(self, node_id: str, host_uuid: str, device_uuid: str, data: dict[str, Any] | None) -> bool:
        key = (node_id, host_uuid, device_uuid)
        if data is None:
            return _store(self._devices, key, None)
        uid = data.get("uid")
        if uid is not None and (isinstance(uid, bool) or not isinstance(uid, int)):
            raise InvalidPresenceError("'uid' must be an integer.")
        return _store(
            self._devices,
            key,
            Device(
                node_id=node_id,
                host_uuid=host_uuid,
                device_uuid=device_uuid,
                uid=uid,
                started=_timestamp(data, "started", required=True) or 0.0,
                driver=_text(data, "driver"),
                device_type=_text(data, "device_type"),
                host_label=_text(data, "host_label"),
                seen_since=_timestamp(data, "seen_since"),
            ),
        )

    def nodes(self) -> list[NodeStatus]:
        """
        Returns
        -------
        list of NodeStatus
            Every node that published its online state or info, sorted by node id.
        """
        return [
            NodeStatus(node_id, self._online.get(node_id), **self._info.get(node_id, {"name": None, "started": None}))
            for node_id in sorted(self._online.keys() | self._info.keys())
        ]

    def devices(self) -> list[Device]:
        """
        Returns
        -------
        list of Device
            The devices currently present: published by the running process of a node that is online. Sorted by node,
            host and device uuid.
        """
        running = {node.node_id: node.started for node in self.nodes() if node.online and node.started is not None}
        return [device for key, device in sorted(self._devices.items()) if running.get(key[0]) == device.started]

    def logs(self, node_id: str) -> dict[str, list[dict[str, Any]] | None]:
        """
        Parameters
        ----------
        node_id: str
            The id of a node (a UUID).

        Returns
        -------
        dict
            ``{"errors": [...], "warnings": [...]}``, the last errors and warnings the node published, the oldest
            first. A list is None, if the node did not publish it (yet).
        """
        node_id = str(UUID(node_id))
        return {kind: self._logs.get((node_id, kind)) for kind in LOG_KINDS}

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            ``{"nodes": [NodeStatus.as_dict()], "devices": [Device.as_dict()]}``, JSON-encodable.
        """
        return {
            "nodes": [node.as_dict() for node in self.nodes()],
            "devices": [device.as_dict() for device in self.devices()],
        }
