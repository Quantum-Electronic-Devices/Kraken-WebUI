"""
Track which Kraken nodes are online and which host of a node discovered which device, as published by the daemon.

Tinkerforge bricklets and APQ LabNodes are not linked to a host in the configuration database: the daemon finds them by
UID on every host of their driver. Each node therefore publishes retained MQTT messages (``node_id`` is the UUID of the
node or ``00000000-0000-0000-0000-000000000000`` if it runs without one):

``nodes/<node_id>/online``
    ``true`` while the node is connected, ``false`` after it stopped (also its last will).
``nodes/<node_id>/info``
    ``{"name": str, "hostname": str, "address": str | null, "version": str, "started": <Unix timestamp>}``.
``nodes/<node_id>/hosts/<host_uuid>/devices/<uid>``
    ``{"started": <timestamp>, "driver": str, "uid": int, "device_type": str, "host_label": str,
    "seen_since": <timestamp>, "device_uuid": str | null}`` while the host sees the device. ``device_uuid`` is the uuid
    of a LabNode, which is the id of its sensor config. An empty payload deletes the retained message when the device
    is gone.

A node that crashes cannot delete its device messages. A device is therefore only current while its node is online and
its ``started`` equals the ``started`` of the node's info, i.e. it was published by the running process. Other topics
below ``nodes/`` are ignored.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID

# All presence topics start with this prefix. The listener always subscribes to PRESENCE_TOPIC_FILTER.
PRESENCE_TOPIC_PREFIX = "nodes/"
PRESENCE_TOPIC_FILTER = "nodes/#"


class InvalidPresenceError(ValueError):
    """Raised if a presence message cannot be parsed."""


@dataclass(frozen=True, slots=True)
class NodeStatus:
    """What a Kraken node published about itself. None if it was not (yet) received."""

    node_id: str
    online: bool | None
    name: str | None
    started: float | None


@dataclass(frozen=True, slots=True)
class Device:  # pylint: disable=too-many-instance-attributes
    """A device a host of a Kraken node reported as present."""

    node_id: str
    host_uuid: str
    uid: int
    started: float
    driver: str
    device_type: str
    host_label: str
    seen_since: float | None
    device_uuid: str | None = None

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
            "uid": self.uid,
            "driver": self.driver,
            "device_type": self.device_type,
            "host_label": self.host_label,
            "seen_since": self.seen_since,
            "device_uuid": self.device_uuid,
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


class PresenceRegistry:
    """The status of the Kraken nodes and the devices their hosts discovered, built from the retained messages."""

    def __init__(self) -> None:
        self._online: dict[str, bool] = {}
        self._info: dict[str, dict[str, Any]] = {}
        self._devices: dict[tuple[str, str, int], Device] = {}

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
        self._online.clear()
        self._info.clear()
        self._devices.clear()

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
            self._handle_online(_uuid(levels[0], "node id"), _decode(payload))
        elif len(levels) == 2 and levels[1] == "info":
            self._handle_info(_uuid(levels[0], "node id"), _object(payload))
        elif len(levels) == 5 and levels[1] == "hosts" and levels[3] == "devices":
            node_id, host_uuid = _uuid(levels[0], "node id"), _uuid(levels[2], "host uuid")
            try:
                uid = int(levels[4])
            except ValueError:
                raise InvalidPresenceError(f"The uid {levels[4]!r} is not an integer.") from None
            self._handle_device(node_id, host_uuid, uid, _object(payload))

    def _handle_online(self, node_id: str, data: Any) -> None:
        if data is None:
            self._online.pop(node_id, None)
        elif isinstance(data, bool):
            self._online[node_id] = data
        else:
            raise InvalidPresenceError("The online state must be true or false.")

    def _handle_info(self, node_id: str, data: dict[str, Any] | None) -> None:
        if data is None:
            self._info.pop(node_id, None)
            return
        self._info[node_id] = {"name": _text(data, "name") or None, "started": _timestamp(data, "started")}

    def _handle_device(self, node_id: str, host_uuid: str, uid: int, data: dict[str, Any] | None) -> None:
        key = (node_id, host_uuid, uid)
        if data is None:
            self._devices.pop(key, None)
            return
        if data.get("uid", uid) != uid or isinstance(data.get("uid"), bool):
            raise InvalidPresenceError("'uid' does not match the topic.")
        device_uuid = _text(data, "device_uuid")
        self._devices[key] = Device(
            node_id=node_id,
            host_uuid=host_uuid,
            uid=uid,
            started=_timestamp(data, "started", required=True) or 0.0,
            driver=_text(data, "driver"),
            device_type=_text(data, "device_type"),
            host_label=_text(data, "host_label"),
            seen_since=_timestamp(data, "seen_since"),
            device_uuid=_uuid(device_uuid, "device uuid") if device_uuid else None,
        )

    def nodes(self) -> list[NodeStatus]:
        """
        Returns
        -------
        list of NodeStatus
            Every node that published its online state or info, sorted by node id.
        """
        return [
            NodeStatus(
                node_id,
                self._online.get(node_id),
                self._info.get(node_id, {}).get("name"),
                self._info.get(node_id, {}).get("started"),
            )
            for node_id in sorted(self._online.keys() | self._info.keys())
        ]

    def devices(self) -> list[Device]:
        """
        Returns
        -------
        list of Device
            The devices currently present: published by the running process of a node that is online. Sorted by node,
            host and uid.
        """
        running = {node.node_id: node.started for node in self.nodes() if node.online and node.started is not None}
        return [device for key, device in sorted(self._devices.items()) if running.get(key[0]) == device.started]

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            ``{"nodes": [{"node_id", "online", "name", "started"}], "devices": [Device.as_dict()]}``, JSON-encodable.
        """
        return {
            "nodes": [
                {"node_id": node.node_id, "online": node.online, "name": node.name, "started": node.started}
                for node in self.nodes()
            ],
            "devices": [device.as_dict() for device in self.devices()],
        }
