"""
Track which host of which Kraken node discovered which device, as published by the Kraken sensor daemon.

Tinkerforge bricklets and APQ LabNodes are not linked to a host in the configuration database: the daemon finds them by
UID on every host of their driver. Each node therefore publishes retained MQTT messages:

``kraken/nodes/<node_id>/status``
    ``{"state": "online", "session": "<id>", "started": <Unix timestamp>}`` while the node runs, and
    ``{"state": "offline", "session": "<id>"}`` (its last will, or sent on shutdown) after it stopped. ``node_id`` is
    the UUID of the node or ``00000000-0000-0000-0000-000000000000`` if the node runs without one.
``kraken/nodes/<node_id>/hosts/<host_uuid>/devices/<uid>``
    ``{"session": "<id>", "driver": str, "uid": int, "device_type": str, "host_label": str, "seen_since": <timestamp>,
    "device_uuid": str | null}`` while the host sees the device. ``device_uuid`` is the uuid of a LabNode, which is the
    id of its sensor config. An empty payload deletes the retained message when the device is gone.

A node that crashes cannot delete its device messages. They are only trusted if their ``session`` matches the session
of the node's current ``online`` status, so stale messages of a previous run are ignored.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID

# All presence topics start with this prefix. The listener always subscribes to PRESENCE_TOPIC_FILTER.
PRESENCE_TOPIC_PREFIX = "kraken/nodes/"
PRESENCE_TOPIC_FILTER = "kraken/nodes/#"
NODE_STATES = ("online", "offline")


class InvalidPresenceError(ValueError):
    """Raised if a presence message cannot be parsed."""


@dataclass(frozen=True, slots=True)
class NodeStatus:
    """The last status a Kraken node published."""

    node_id: str
    state: str
    session: str
    started: float | None


@dataclass(frozen=True, slots=True)
class Device:  # pylint: disable=too-many-instance-attributes
    """A device a host of a Kraken node reported as present."""

    node_id: str
    host_uuid: str
    uid: int
    session: str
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
            The JSON-encodable representation (without the session).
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


def _text(payload: dict[str, Any], key: str, *, required: bool = True) -> str:
    """A string field of a payload."""
    value = payload.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value):
        raise InvalidPresenceError(f"'{key}' must be a non-empty string.")
    return value


def _timestamp(payload: dict[str, Any], key: str) -> float | None:
    """An optional Unix timestamp field of a payload."""
    value = payload.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidPresenceError(f"'{key}' must be a Unix timestamp.")
    return float(value)


def _decode(payload: Any) -> dict[str, Any] | None:
    """Decode a JSON object payload. Returns None for an empty payload (a deleted retained message)."""
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", errors="replace")
    if payload is None or payload == "":
        return None
    try:
        data = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise InvalidPresenceError(f"The payload is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise InvalidPresenceError("The payload must be a JSON object.")
    return data


class PresenceRegistry:
    """The status of the Kraken nodes and the devices their hosts discovered, built from the retained messages."""

    def __init__(self) -> None:
        self._nodes: dict[str, NodeStatus] = {}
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
            True if the topic belongs to the presence messages and must not be treated as sensor data.
        """
        return topic.startswith(PRESENCE_TOPIC_PREFIX)

    def clear(self) -> None:
        """Forget everything, e.g. before the retained messages are received again after a reconnect."""
        self._nodes.clear()
        self._devices.clear()

    def handle(self, topic: str, payload: Any) -> None:
        """
        Apply a presence message.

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
        if len(levels) == 2 and levels[1] == "status":
            self._handle_status(_uuid(levels[0], "node id"), _decode(payload))
        elif len(levels) == 5 and levels[1] == "hosts" and levels[3] == "devices":
            node_id, host_uuid = _uuid(levels[0], "node id"), _uuid(levels[2], "host uuid")
            try:
                uid = int(levels[4])
            except ValueError:
                raise InvalidPresenceError(f"The uid {levels[4]!r} is not an integer.") from None
            self._handle_device(node_id, host_uuid, uid, _decode(payload))
        else:
            raise InvalidPresenceError("Unknown presence topic.")

    def _handle_status(self, node_id: str, data: dict[str, Any] | None) -> None:
        if data is None:
            self._nodes.pop(node_id, None)
            return
        state = data.get("state")
        if state not in NODE_STATES:
            raise InvalidPresenceError(f"'state' must be one of {', '.join(NODE_STATES)}.")
        self._nodes[node_id] = NodeStatus(node_id, state, _text(data, "session"), _timestamp(data, "started"))

    def _handle_device(self, node_id: str, host_uuid: str, uid: int, data: dict[str, Any] | None) -> None:
        key = (node_id, host_uuid, uid)
        if data is None:
            self._devices.pop(key, None)
            return
        if data.get("uid", uid) != uid or isinstance(data.get("uid"), bool):
            raise InvalidPresenceError("'uid' does not match the topic.")
        device_uuid = _text(data, "device_uuid", required=False)
        self._devices[key] = Device(
            node_id=node_id,
            host_uuid=host_uuid,
            uid=uid,
            session=_text(data, "session"),
            driver=_text(data, "driver", required=False),
            device_type=_text(data, "device_type", required=False),
            host_label=_text(data, "host_label", required=False),
            seen_since=_timestamp(data, "seen_since"),
            device_uuid=_uuid(device_uuid, "device uuid") if device_uuid else None,
        )

    def nodes(self) -> list[NodeStatus]:
        """
        Returns
        -------
        list of NodeStatus
            The last status of every node, sorted by node id.
        """
        return sorted(self._nodes.values(), key=lambda node: node.node_id)

    def devices(self) -> list[Device]:
        """
        Returns
        -------
        list of Device
            The devices currently present: reported in the current session of a node that is online. Sorted by node,
            host and uid.
        """
        online = {node.node_id: node.session for node in self._nodes.values() if node.state == "online"}
        return [device for key, device in sorted(self._devices.items()) if online.get(key[0]) == device.session]

    def as_dict(self) -> dict[str, Any]:
        """
        Returns
        -------
        dict
            ``{"nodes": [{"node_id", "state", "started"}], "devices": [Device.as_dict()]}``, JSON-encodable.
        """
        return {
            "nodes": [{"node_id": node.node_id, "state": node.state, "started": node.started} for node in self.nodes()],
            "devices": [device.as_dict() for device in self.devices()],
        }
