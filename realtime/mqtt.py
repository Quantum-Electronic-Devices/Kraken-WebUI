"""
Receive the sensor data published by the Kraken sensor daemon from the MQTT broker and feed it to the hub.

The daemon publishes every measurement to the MQTT topic configured for the sensor as a JSON object::

    {"timestamp": 1700000000.5, "uuid": "...", "sid": 0, "value": 21.5, "unit": "°C"}

Instruments report overloads as NaN or +-Infinity, which the daemon encodes as the non-standard JSON tokens ``NaN``,
``Infinity`` and ``-Infinity``. These are accepted here.

The listener is started lazily by :func:`ensure_listener_started` from the event loop of the ASGI server, when the
first client requests live data. There is one listener per process.

The listener also always subscribes to the presence messages of the Kraken nodes (which host discovered which device),
see :mod:`realtime.presence`. They are kept in :attr:`MqttListener.presence` and never published to the hub. After
subscribing, it asks the nodes to publish them again, so the MQTT user of the web interface must be allowed to publish
to ``nodes/announce``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import itertools
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Any
from uuid import uuid4

import aiomqtt

from core.subscription import cancel_task
from realtime import events
from realtime.hub import DataPoint, LiveDataHub, get_hub, validate_topic_filter
from realtime.presence import ANNOUNCE_TOPIC, PRESENCE_TOPIC_FILTER, InvalidPresenceError, PresenceRegistry
from service import effective

logger = logging.getLogger(__name__)

# A host with an optional port: Either "[IPv6 address]:port" or "hostname:port". Same syntax as the sensor daemon.
HOST_PORT_REGEX = re.compile(r"^(?:\[(?P<ipv6>[^\]]+)\]|(?P<hostname>[^:\[\]]+))(?::(?P<port>[0-9]{1,5}))?$")
HOSTNAME_LABEL_REGEX = re.compile(r"^[0-9A-Za-z_](?:[0-9A-Za-z_-]{0,61}[0-9A-Za-z_])?$")
DEFAULT_MQTT_PORT = 1883

# The QoS of the request to the nodes to publish their status again. The request must not get lost.
ANNOUNCE_QOS = 1
# The QoS used to subscribe. The live view does not need guaranteed delivery, so the cheapest level is used.
SUBSCRIBE_QOS = 0
# Bound the number of messages queued in the MQTT client, so that memory cannot grow without limit.
MAX_QUEUED_INCOMING_MESSAGES = 10_000
# Reconnect backoff in seconds: Starts at the minimum and doubles after every failed attempt up to the maximum.
RECONNECT_INTERVAL_MIN = 1.0
RECONNECT_INTERVAL_MAX = 30.0
# Invalid payloads are always logged at debug level, but at most once per interval (in seconds) as a warning.
INVALID_PAYLOAD_LOG_INTERVAL = 60.0
# Setting one of these attributes of the listener to a new value changes its status (see MqttListener.status): the
# WebSocket connections are told, see realtime.events. The message counters are not among them: they change with
# every message and are sent along with the next change.
STATUS_ATTRIBUTES = frozenset({"state", "broker", "last_error"})


class InvalidPayloadError(ValueError):
    """Raised if an MQTT message is not a valid data point."""


class ListenerState(StrEnum):
    """The connection state of the MQTT listener."""

    STOPPED = "stopped"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    MISCONFIGURED = "misconfigured"


def parse_host(host: str) -> tuple[str, int]:
    """
    Parse a hostname, IPv4 or IPv6 address with an optional port. IPv6 addresses must be enclosed in brackets.

    Parameters
    ----------
    host: str
        The host to parse, e.g. "example.com:1883", "mqtt_broker", "192.168.1.2:1883" or "[::1]:1883".

    Returns
    -------
    tuple of str and int
        The hostname or address and the port. If no port or port 0 is given, the MQTT default port 1883 is returned.

    Raises
    ------
    ValueError
        If the host is not a valid hostname, address or port.
    """
    match = HOST_PORT_REGEX.match(host)
    if match is None:
        raise ValueError(f"'{host}' is not a valid hostname.")
    port = int(match.group("port")) if match.group("port") else 0
    if port > 65535:
        raise ValueError(f"'{host}' has an invalid port number.")
    port = port or DEFAULT_MQTT_PORT

    if match.group("ipv6") is not None:
        try:
            return str(ipaddress.IPv6Address(match.group("ipv6"))), port
        except ValueError:
            raise ValueError(f"'{host}' is not a valid IPv6 address.") from None

    hostname = match.group("hostname")
    labels = hostname[:-1].split(".") if hostname.endswith(".") else hostname.split(".")
    if len(hostname) > 255 or not all(HOSTNAME_LABEL_REGEX.match(label) for label in labels):
        raise ValueError(f"'{host}' is not a valid hostname.")
    return hostname, port


def parse_hosts(value: str) -> list[tuple[str, int]]:
    """
    Parse the comma-separated list of MQTT brokers used by the sensor daemon (``MQTT_HOST``).

    Parameters
    ----------
    value: str
        Either a single host or a comma-separated list of hosts, e.g. "broker1:1883,[::1]:1884,broker2".

    Returns
    -------
    list of tuple of str and int
        The (hostname, port) tuples.

    Raises
    ------
    ValueError
        If one of the hosts is invalid.
    """
    try:
        return [parse_host(host.strip()) for host in value.split(",")]
    except ValueError as exc:
        raise ValueError(f"'{value}' is not a valid hostname or list of hostnames. {exc}") from None


def format_host(host: tuple[str, int]) -> str:
    """
    Format a host as "hostname:port", enclosing IPv6 addresses in brackets.

    Parameters
    ----------
    host: tuple of str and int
        The hostname and port.

    Returns
    -------
    str
        The formatted host.
    """
    hostname, port = host
    return f"[{hostname}]:{port}" if ":" in hostname else f"{hostname}:{port}"


def parse_payload(topic: str, payload: Any) -> DataPoint:
    """
    Parse and validate a data point published by the sensor daemon.

    Parameters
    ----------
    topic: str
        The MQTT topic of the message.
    payload: Any
        The payload of the message, usually bytes containing a JSON object.

    Returns
    -------
    DataPoint
        The data point.

    Raises
    ------
    InvalidPayloadError
        If the payload is not a valid data point.
    """
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidPayloadError("The payload is not valid UTF-8.") from None
    if not isinstance(payload, str):
        raise InvalidPayloadError(f"Unexpected payload type {type(payload).__name__}.")
    try:
        # Python accepts the non-standard tokens NaN, Infinity and -Infinity by default.
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise InvalidPayloadError(f"Invalid JSON: {exc.msg}.") from None
    if not isinstance(data, dict):
        raise InvalidPayloadError("The payload is not a JSON object.")

    timestamp = data.get("timestamp")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
        raise InvalidPayloadError("The timestamp must be a finite number.")
    sid = data.get("sid")
    if isinstance(sid, bool) or not isinstance(sid, int):
        raise InvalidPayloadError("The sid must be an integer.")
    uuid, unit = data.get("uuid"), data.get("unit", "")
    if not isinstance(uuid, str) or not isinstance(unit, str):
        raise InvalidPayloadError("The uuid and the unit must be strings.")
    value = data.get("value")
    if value is not None and not isinstance(value, (int, float, str, bool)):
        raise InvalidPayloadError("The value must be a JSON scalar.")
    return DataPoint(topic=topic, timestamp=float(timestamp), value=value, unit=unit, uuid=uuid, sid=sid)


class MqttListener:  # pylint: disable=too-many-instance-attributes
    """
    Subscribe to the MQTT broker and publish the received data points to the hub.

    The listener connects to the brokers in turn. If a connection fails or is lost, it waits with exponential backoff
    before connecting to the next broker of the list.

    Changes of its state, its broker or its last error and of the presence registry are reported to
    :mod:`realtime.events`.

    Parameters
    ----------
    hub: LiveDataHub
        The hub the data points are published to.
    hosts: sequence of tuple of str and int
        The brokers as (hostname, port) tuples.
    topics: sequence of str
        The topic filters to subscribe to.
    username: str or None, default=None
        The username used for authentication. None if no authentication is required.
    password: str or None, default=None
        The password used for authentication.
    client_factory: callable or None, default=None
        Creates the MQTT client. Defaults to :class:`aiomqtt.Client`. Replaced by tests.
    """

    def __init__(  # pylint: disable=too-many-arguments
        self,
        hub: LiveDataHub,
        hosts: Sequence[tuple[str, int]],
        topics: Sequence[str],
        *,
        username: str | None = None,
        password: str | None = None,
        client_factory: Callable[..., aiomqtt.Client] | None = None,
    ) -> None:
        if not hosts:
            raise ValueError("At least one MQTT broker is required.")
        if not topics:
            raise ValueError("At least one MQTT topic is required.")
        for topic in topics:
            validate_topic_filter(topic)
        self.hub = hub
        self.hosts = list(hosts)
        self.topics = list(topics)
        self.presence = PresenceRegistry(on_change=events.notify)
        self._username = username or None
        self._password = password or None
        self._client_factory = client_factory
        self._identifier = f"kraken-webui-{uuid4().hex[:12]}"
        self._task: asyncio.Task[None] | None = None
        self.state = ListenerState.STOPPED
        self.broker: tuple[str, int] | None = None
        self.last_error: str | None = None
        self._previous_error: str | None = None
        self.last_error_time: float | None = None
        self.last_message_time: float | None = None
        self.messages_received = 0
        self.messages_invalid = 0
        self._invalid_since_warning = 0
        self._last_invalid_warning: float | None = None

    def __setattr__(self, name: str, value: Any) -> None:
        """Set an attribute and report a change of the status, see ``STATUS_ATTRIBUTES``."""
        changed = name in STATUS_ATTRIBUTES and getattr(self, name, None) != value
        super().__setattr__(name, value)
        if changed:
            events.notify(events.STATUS)

    @classmethod
    def from_settings(cls, hub: LiveDataHub) -> MqttListener:
        """
        Create a listener configured by the effective MQTT settings, see :func:`service.effective.mqtt_settings`.

        Parameters
        ----------
        hub: LiveDataHub
            The hub the data points are published to.

        Returns
        -------
        MqttListener
            The new listener, which is not started yet.

        Raises
        ------
        ValueError
            If the configuration is invalid.
        """
        config = effective.mqtt_settings()
        return cls(
            hub,
            parse_hosts(config["hosts"] or ""),
            config["topics"],
            username=config["username"],
            password=config["password"],
        )

    @property
    def subscriptions(self) -> list[str]:
        """
        Returns
        -------
        list of str
            The configured topic filters plus the presence topics, unless "#" already covers them.
        """
        if "#" in self.topics or PRESENCE_TOPIC_FILTER in self.topics:
            return list(self.topics)
        return [*self.topics, PRESENCE_TOPIC_FILTER]

    @property
    def running(self) -> bool:
        """Return True if the listener task is running."""
        return self._task is not None and not self._task.done()

    def start(self) -> asyncio.Task[None]:
        """
        Start the listener task on the running event loop. Starting a running listener is a no-op.

        Returns
        -------
        asyncio.Task
            The listener task.
        """
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(), name="realtime-mqtt-listener")
        return self._task

    async def stop(self) -> None:
        """Stop the listener and wait until the task has finished."""
        task, self._task = self._task, None
        await cancel_task(task)
        self.state = ListenerState.STOPPED
        self.broker = None

    def status(self) -> dict[str, Any]:
        """
        Return the state of the listener.

        Returns
        -------
        dict
            A JSON-encodable dict, see :func:`get_listener_status`.
        """
        return {
            "state": str(self.state),
            "connected": self.state == ListenerState.CONNECTED,
            "broker": format_host(self.broker) if self.broker is not None else None,
            "brokers": [format_host(host) for host in self.hosts],
            "topics": self.topics,
            "last_error": self.last_error,
            "last_error_time": self.last_error_time,
            "last_message_time": self.last_message_time,
            "messages_received": self.messages_received,
            "messages_invalid": self.messages_invalid,
        }

    def handle_message(self, topic: str, payload: Any) -> None:
        """
        Parse a message and publish the data point to the hub. Invalid messages are logged and dropped.

        Parameters
        ----------
        topic: str
            The MQTT topic of the message.
        payload: Any
            The payload of the message.
        """
        self.last_message_time = time.time()
        self.messages_received += 1
        if self.presence.is_presence_topic(topic):
            try:
                self.presence.handle(topic, payload)
            except InvalidPresenceError as exc:
                self._report_invalid_payload(topic, exc)
            return
        try:
            point = parse_payload(topic, payload)
        except InvalidPayloadError as exc:
            self._report_invalid_payload(topic, exc)
        else:
            self.hub.publish(point)

    def _report_invalid_payload(self, topic: str, exc: ValueError) -> None:
        """
        Log an invalid payload. A warning is logged at most once per ``INVALID_PAYLOAD_LOG_INTERVAL``.

        Parameters
        ----------
        topic: str
            The MQTT topic of the message.
        exc: ValueError
            The reason why the payload is invalid (InvalidPayloadError or InvalidPresenceError).
        """
        self.messages_invalid += 1
        self._invalid_since_warning += 1
        logger.debug("Dropping invalid MQTT message on topic '%s': %s", topic, exc)
        now = time.monotonic()
        if self._last_invalid_warning is None or now - self._last_invalid_warning >= INVALID_PAYLOAD_LOG_INTERVAL:
            logger.warning(
                "Dropped %i invalid MQTT message(s). Last one on topic '%s': %s",
                self._invalid_since_warning,
                topic,
                exc,
            )
            self._last_invalid_warning = now
            self._invalid_since_warning = 0

    def _set_error(self, host: tuple[str, int], error: str) -> None:
        """
        Record a connection error and log it, unless it repeats the previous error (of any broker).

        Parameters
        ----------
        host: tuple of str and int
            The broker.
        error: str
            The error message.
        """
        message = f"MQTT broker {format_host(host)}: {error}"
        if error != self._previous_error:  # Do not flood the log while rotating through the brokers
            logger.error("%s. Retrying.", message)
        self._previous_error = error
        self.last_error = message
        self.last_error_time = time.time()

    async def _listen(self, host: tuple[str, int]) -> None:
        """
        Connect to a broker and process the messages until the connection is lost.

        Parameters
        ----------
        host: tuple of str and int
            The broker.
        """
        client_factory = self._client_factory or aiomqtt.Client
        async with client_factory(
            hostname=host[0],
            port=host[1],
            username=self._username,
            password=self._password,
            identifier=self._identifier,
            max_queued_incoming_messages=MAX_QUEUED_INCOMING_MESSAGES,
        ) as client:
            # The retained presence messages are delivered again after subscribing.
            self.presence.clear()
            for topic in self.subscriptions:
                await client.subscribe(topic, qos=SUBSCRIBE_QOS)
            # Some brokers do not deliver retained messages to subscriptions with wildcards: ask the nodes instead.
            await client.publish(ANNOUNCE_TOPIC, qos=ANNOUNCE_QOS)
            self.state = ListenerState.CONNECTED
            self.last_error = self._previous_error = None
            logger.info(
                "Connected to MQTT broker %s, subscribed to %s.", format_host(host), ", ".join(self.subscriptions)
            )
            async for message in client.messages:
                self.handle_message(message.topic.value, message.payload)

    async def run(self) -> None:
        """Connect to the brokers in turn and process the messages forever. Cancel the task to stop."""
        backoff = 0.0
        hosts = itertools.cycle(self.hosts)
        while True:
            host = next(hosts)
            if backoff:
                self.state = ListenerState.DISCONNECTED
                await asyncio.sleep(backoff)
            self.state = ListenerState.CONNECTING
            self.broker = host
            try:
                await self._listen(host)
            except aiomqtt.MqttError as exc:
                self._set_error(host, str(exc))
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # Keep the listener alive whatever happens, e.g. a refused connection raised as OSError.
                logger.exception("Unexpected error of the MQTT listener (broker %s).", format_host(host))
                self._set_error(host, f"{type(exc).__name__}: {exc}")
            else:
                self._set_error(host, "Connection closed")
            if self.state == ListenerState.CONNECTED:
                backoff = 0.0  # The connection was fine, so start over with the minimum backoff.
            backoff = min(max(backoff * 2, RECONNECT_INTERVAL_MIN), RECONNECT_INTERVAL_MAX)


_listener: MqttListener | None = None  # pylint: disable=invalid-name
_listener_loop: asyncio.AbstractEventLoop | None = None  # pylint: disable=invalid-name
_config_error: str | None = None  # pylint: disable=invalid-name
_listener_lock = threading.Lock()


def _listener_replaced() -> None:
    """Report that the listener of this process was started, stopped or replaced: its status, presence and logs."""
    for stream in (events.STATUS, events.DEVICES, events.ALL_LOGS):
        events.notify(stream)


def ensure_listener_started() -> MqttListener | None:
    """
    Start the MQTT listener of this process on the running event loop, unless it is already running.

    This function does not await anything, so concurrent requests on the same event loop cannot start two listeners.
    A lock guards against calls from other threads. If the listener was started on an event loop that is no longer
    running, e.g. in tests, a new listener is started on the current loop.

    Returns
    -------
    MqttListener or None
        The listener or None if the MQTT configuration is invalid.

    Raises
    ------
    RuntimeError
        If there is no running event loop.
    """
    global _listener, _listener_loop, _config_error  # pylint: disable=global-statement
    loop = asyncio.get_running_loop()
    with _listener_lock:
        if _listener is not None and _listener_loop is loop and _listener.running:
            return _listener
        if _config_error is not None:
            return None
        listener: MqttListener | None = None
        try:
            listener = MqttListener.from_settings(get_hub())
        except ValueError as exc:
            _config_error = str(exc)
            logger.error("Invalid MQTT configuration, live data is disabled: %s", exc)
        else:
            _listener, _listener_loop = listener, loop
            listener.start()
    _listener_replaced()
    return listener


async def stop_listener() -> None:
    """Stop the MQTT listener of this process and forget the configuration error, if any. Used by tests and shutdown."""
    global _listener, _listener_loop, _config_error  # pylint: disable=global-statement
    with _listener_lock:
        listener, _listener, _listener_loop, _config_error = _listener, None, None, None
    if listener is not None:
        await listener.stop()
    _listener_replaced()


async def restart_listener() -> MqttListener | None:
    """
    Apply changed MQTT settings: stop the listener of this process and start a new one with the current settings.

    The listener is started lazily, when the first client requests live data. If it has not been started yet, it is
    not started here either; the next request starts it with the new settings. A listener disabled by an invalid
    configuration is started again, as the configuration may be valid now. Must be called on the event loop the
    listener should run on, i.e. that of the ASGI server.

    Returns
    -------
    MqttListener or None
        The new listener, or None if none was started or the new configuration is invalid.
    """
    with _listener_lock:
        was_started = _listener is not None or _config_error is not None
    await stop_listener()
    return ensure_listener_started() if was_started else None


def get_presence() -> PresenceRegistry | None:
    """
    Returns
    -------
    PresenceRegistry or None
        The presence registry of the running listener, or None if there is no listener.
    """
    with _listener_lock:
        return _listener.presence if _listener is not None else None


def get_listener_status() -> dict[str, Any]:
    """
    Return the state of the MQTT listener of this process.

    Returns
    -------
    dict
        The keys ``state`` (stopped, connecting, connected, disconnected or misconfigured), ``connected``, ``broker``
        (the current broker or None), ``brokers``, ``topics``, ``last_error``, ``last_error_time`` (Unix timestamp),
        ``last_message_time`` (Unix timestamp), ``messages_received`` and ``messages_invalid``.
    """
    with _listener_lock:
        listener, config_error = _listener, _config_error
    if listener is not None:
        return listener.status()
    return {
        "state": str(ListenerState.MISCONFIGURED if config_error is not None else ListenerState.STOPPED),
        "connected": False,
        "broker": None,
        "brokers": [],
        "topics": [],
        "last_error": config_error,
        "last_error_time": None,
        "last_message_time": None,
        "messages_received": 0,
        "messages_invalid": 0,
    }
