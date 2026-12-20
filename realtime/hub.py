"""
The in-process hub that distributes the live sensor data to the browsers.

The MQTT listener (see :mod:`realtime.mqtt`) publishes every data point to the hub. The hub keeps a ring buffer of the
most recent points of every channel, so that a freshly opened plot can be pre-filled, and fans the points out to all
subscribers, typically one per page that shows the live data (the stream ``data`` of its WebSocket, see
:mod:`realtime.consumers`).

Each subscriber has a bounded buffer. If a subscriber cannot keep up, e.g. because a browser tab is in the background
or the network is slow, the oldest points in its buffer are discarded. Publishing never blocks, so a slow subscriber
can never stall the MQTT listener or the other subscribers.

The hub is not thread-safe. It must only be used from the event loop that runs the ASGI application.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from core.sorting import natural_sorted
from core.subscription import BufferedSubscription
from realtime import events
from realtime.topics import validate_topic_filter
from service import effective

# The default number of points buffered per subscriber before the oldest points are dropped.
DEFAULT_QUEUE_SIZE = 10_000
# The weight of the newest sample interval in the exponential moving average used to estimate the update rate.
RATE_SMOOTHING = 0.2

# A measurement value. The daemon sends numbers, but anything else that is a JSON scalar is passed through.
Value = int | float | str | bool | None


def json_safe(value: Value) -> Value:
    """
    Make a value encodable as standard JSON.

    Parameters
    ----------
    value: int or float or str or bool or None
        The value to encode.

    Returns
    -------
    int or float or str or bool or None
        The value itself or ``None`` if it is a non-finite float (NaN, Infinity or -Infinity), because those are not
        valid JSON. Plotting libraries draw ``null`` as a gap, which is the expected behaviour for an overload.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def is_finite_number(value: Any) -> TypeGuard[int | float]:
    """
    Tell whether a decoded JSON value is a number that a float can hold, e.g. a timestamp.

    Parameters
    ----------
    value: Any
        The decoded value.

    Returns
    -------
    bool
        False for anything but an integer or a float (also for a boolean), for NaN and +-Infinity, and for an integer
        beyond the range of a float (JSON allows any number of digits), which :func:`float` and :func:`math.isfinite`
        raise an :class:`OverflowError` for.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def topic_matches(topic_filter: str, topic: str) -> bool:
    """
    Test whether a topic matches an MQTT topic filter.

    Parameters
    ----------
    topic_filter: str
        A valid topic filter, see :func:`validate_topic_filter`.
    topic: str
        The topic name, which must not contain wildcards.

    Returns
    -------
    bool
        True if the topic matches the filter. Following the MQTT specification, topics starting with ``$`` are not
        matched by filters starting with a wildcard and ``a/#`` also matches the parent level ``a``.
    """
    if topic.startswith("$") and topic_filter[:1] in ("+", "#"):
        return False
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")
    for index, level in enumerate(filter_levels):
        if level == "#":
            return True
        if index >= len(topic_levels) or level not in ("+", topic_levels[index]):
            return False
    return len(filter_levels) == len(topic_levels)


@dataclass(frozen=True, slots=True)
class DataPoint:
    """
    A single measurement published by the sensor daemon.

    Parameters
    ----------
    topic: str
        The MQTT topic the point was published to. It identifies the channel.
    timestamp: float
        The time of the measurement as Unix timestamp in seconds.
    value: int or float or str or bool or None
        The measured value. NaN and +-Infinity are kept as floats, they are only converted when encoding.
    unit: str
        The unit of the value.
    uuid: str
        The UUID of the sensor.
    sid: int
        The id of the channel of the sensor.
    """

    topic: str
    timestamp: float
    value: Value
    unit: str
    uuid: str
    sid: int

    def as_dict(self) -> dict[str, Any]:
        """
        Return the point as a JSON-encodable dict.

        Returns
        -------
        dict
            The keys ``topic``, ``timestamp``, ``value``, ``unit``, ``uuid`` and ``sid``. Non-finite values are
            replaced by ``None``.
        """
        return {
            "topic": self.topic,
            "timestamp": self.timestamp,
            "value": json_safe(self.value),
            "unit": self.unit,
            "uuid": self.uuid,
            "sid": self.sid,
        }


@dataclass(slots=True)
class Channel:  # pylint: disable=too-many-instance-attributes
    """
    The state of a single channel (MQTT topic) and its most recent data points.

    Parameters
    ----------
    topic: str
        The MQTT topic of the channel.
    history_size: int
        The number of data points kept in the ring buffer.
    """

    topic: str
    history_size: int
    uuid: str = ""
    sid: int = 0
    unit: str = ""
    last_value: Value = None
    last_timestamp: float | None = None
    message_count: int = 0
    _mean_interval: float | None = None
    history: deque[DataPoint] = field(init=False)

    def __post_init__(self) -> None:
        """Create the ring buffer."""
        self.history = deque(maxlen=self.history_size)

    @property
    def rate(self) -> float | None:
        """
        Return the approximate update rate in Hz, estimated from the timestamps of the data points.

        Returns
        -------
        float or None
            The rate or None if it is unknown, because there were not enough points with increasing timestamps, or
            the timestamps are so close that the rate is no finite number (which is no JSON either).
        """
        if self._mean_interval is None:
            return None
        rate = 1 / self._mean_interval
        return rate if math.isfinite(rate) else None

    def add(self, point: DataPoint) -> None:
        """
        Add a data point to the history and update the metadata of the channel.

        Parameters
        ----------
        point: DataPoint
            The new data point.
        """
        # The difference of two finite timestamps may overflow, and the mean would never be finite again
        interval = math.inf if self.last_timestamp is None else point.timestamp - self.last_timestamp
        if 0 < interval < math.inf:
            if self._mean_interval is None:
                self._mean_interval = interval
            else:
                self._mean_interval += RATE_SMOOTHING * (interval - self._mean_interval)
        self.uuid = point.uuid
        self.sid = point.sid
        self.unit = point.unit
        self.last_value = point.value
        self.last_timestamp = point.timestamp
        self.message_count += 1
        self.history.append(point)

    def as_dict(self) -> dict[str, Any]:
        """
        Return the metadata and the latest value of the channel as a JSON-encodable dict.

        Returns
        -------
        dict
            The keys ``topic``, ``uuid``, ``sid``, ``unit``, ``value``, ``timestamp``, ``message_count`` and ``rate``.
        """
        return {
            "topic": self.topic,
            "uuid": self.uuid,
            "sid": self.sid,
            "unit": self.unit,
            "value": json_safe(self.last_value),
            "timestamp": self.last_timestamp,
            "message_count": self.message_count,
            "rate": self.rate,
        }


class Subscription(BufferedSubscription[DataPoint]):
    """
    The receiving end of a hub subscription. Create it with :meth:`LiveDataHub.subscribe`.

    The subscription can be consumed point by point as an async iterator or in batches using :meth:`wait` and
    :meth:`drain`. It should be closed when it is no longer needed, either explicitly using :meth:`close` or by using
    it as a context manager.

    Parameters
    ----------
    hub: LiveDataHub
        The hub this subscription belongs to.
    topic_filters: iterable of str
        MQTT topic filters. If empty, all topics are received.
    maxsize: int
        The maximum number of buffered points. If the buffer is full, the oldest point is dropped.
    """

    def __init__(self, hub: LiveDataHub, topic_filters: Iterable[str], maxsize: int) -> None:
        self.topic_filters: tuple[str, ...] = tuple(topic_filters)
        for topic_filter in self.topic_filters:
            validate_topic_filter(topic_filter)
        super().__init__(hub, maxlen=maxsize)
        self._match_cache: dict[str, bool] = {}
        self._dropped = 0

    def matches(self, topic: str) -> bool:
        """
        Test whether the subscription receives the topic.

        Parameters
        ----------
        topic: str
            The topic of a channel.

        Returns
        -------
        bool
            True if no filter was given or if one of the filters matches.
        """
        result = self._match_cache.get(topic)
        if result is None:
            result = not self.topic_filters or any(topic_matches(flt, topic) for flt in self.topic_filters)
            self._match_cache[topic] = result
        return result

    def put(self, point: DataPoint) -> None:
        """
        Add a point to the buffer without blocking. If the buffer is full, the oldest point is dropped.

        Parameters
        ----------
        point: DataPoint
            The point to add.
        """
        if len(self._buffer) == self._buffer.maxlen:
            self._dropped += 1
        self._append(point)

    def take_dropped(self) -> int:
        """
        Return the number of points dropped due to a full buffer since the last call and reset the counter.

        Returns
        -------
        int
            The number of dropped points.
        """
        dropped, self._dropped = self._dropped, 0
        return dropped

    def __aiter__(self) -> AsyncIterator[DataPoint]:
        """Iterate over the data points until the subscription is closed."""
        return self

    async def __anext__(self) -> DataPoint:
        """
        Return the next point.

        Raises
        ------
        StopAsyncIteration
            If the subscription was closed and all buffered points were consumed.
        """
        while not self._buffer:
            if self.closed:
                raise StopAsyncIteration
            await self.wait()
        return self._buffer.popleft()


class LiveDataHub:
    """
    Distribute live data points to subscribers and keep a short history of every channel.

    Parameters
    ----------
    history_size: int
        The number of data points kept per channel.
    queue_size: int
        The default size of the buffer of each subscriber.
    """

    def __init__(self, history_size: int = 1000, queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        if history_size < 1 or queue_size < 1:
            raise ValueError("The history and queue sizes must be positive.")
        self.history_size = history_size
        self.queue_size = queue_size
        self._channels: dict[str, Channel] = {}
        self._subscriptions: set[Subscription] = set()

    @property
    def subscriber_count(self) -> int:
        """Return the number of active subscriptions."""
        return len(self._subscriptions)

    @property
    def channel_count(self) -> int:
        """Return the number of known channels."""
        return len(self._channels)

    def publish(self, point: DataPoint) -> None:
        """
        Store a data point and hand it to all matching subscribers. This never blocks. The WebSocket connections are
        told that the channels changed, see :mod:`realtime.events`.

        Parameters
        ----------
        point: DataPoint
            The new data point.
        """
        channel = self._channels.get(point.topic)
        if channel is None:
            channel = self._channels[point.topic] = Channel(point.topic, self.history_size)
        channel.add(point)
        for subscription in self._subscriptions:
            if subscription.matches(point.topic):
                subscription.put(point)
        events.notify(events.CHANNELS)

    def subscribe(self, topic_filters: Iterable[str] = (), maxsize: int | None = None) -> Subscription:
        """
        Register a new subscriber.

        Parameters
        ----------
        topic_filters: iterable of str, default=()
            MQTT topic filters, wildcards are supported. If empty, all topics are received.
        maxsize: int or None, default=None
            The size of the subscriber buffer. Defaults to the queue size of the hub.

        Returns
        -------
        Subscription
            The new subscription. It must be closed when it is no longer needed.

        Raises
        ------
        ValueError
            If a topic filter is invalid.
        """
        subscription = Subscription(self, topic_filters, maxsize or self.queue_size)
        self._subscriptions.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        """
        Remove a subscriber. Removing an unknown subscriber is a no-op.

        Parameters
        ----------
        subscription: Subscription
            The subscription to remove.
        """
        self._subscriptions.discard(subscription)

    def channels(self, topic_filters: Iterable[str] = ()) -> list[Channel]:
        """
        Return the known channels, sorted by topic in natural order (see :func:`core.sorting.natural_key`).

        Parameters
        ----------
        topic_filters: iterable of str, default=()
            Only return channels matching one of these MQTT topic filters. If empty, all channels are returned.

        Returns
        -------
        list of Channel
            The channels.
        """
        topic_filters = tuple(topic_filters)
        return [
            channel
            for topic, channel in natural_sorted(self._channels.items(), key=lambda item: item[0])
            if not topic_filters or any(topic_matches(flt, topic) for flt in topic_filters)
        ]

    def set_history_size(self, history_size: int) -> None:
        """
        Change the number of data points kept per channel. Shrinking drops the oldest points.

        Parameters
        ----------
        history_size: int
            The new history size.

        Raises
        ------
        ValueError
            If the size is not positive.
        """
        if history_size < 1:
            raise ValueError("The history size must be positive.")
        self.history_size = history_size
        for channel in self._channels.values():
            channel.history_size = history_size
            channel.history = deque(channel.history, maxlen=history_size)

    def close(self) -> None:
        """Close all subscriptions and forget all channels."""
        for subscription in list(self._subscriptions):
            subscription.close()
        self._channels.clear()


_hub: LiveDataHub | None = None  # pylint: disable=invalid-name
_hub_lock = threading.Lock()


def get_hub() -> LiveDataHub:
    """
    Return the hub of this process. It is created on first use with the effective history size, see
    :func:`service.effective.mqtt_settings`.

    Returns
    -------
    LiveDataHub
        The process-wide hub.
    """
    global _hub  # pylint: disable=global-statement
    with _hub_lock:
        if _hub is None:
            _hub = LiveDataHub(history_size=effective.value("realtime_history_size"))
        return _hub


def apply_history_size() -> None:
    """Apply the effective history size to the hub of this process, if it exists. Used after a settings change."""
    with _hub_lock:
        if _hub is not None:
            _hub.set_history_size(effective.value("realtime_history_size"))


def reset_hub() -> None:
    """Close the hub of this process, so that the next call to :func:`get_hub` creates a new one. Used by tests."""
    global _hub  # pylint: disable=global-statement
    with _hub_lock:
        if _hub is not None:
            _hub.close()
        _hub = None
