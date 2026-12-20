"""Tests of the live data hub."""

import asyncio
import json
import math

from django.test import SimpleTestCase, override_settings

from realtime import hub as hub_module
from realtime.hub import (
    Channel,
    DataPoint,
    LiveDataHub,
    get_hub,
    is_finite_number,
    json_safe,
    reset_hub,
    topic_matches,
)
from realtime.topics import validate_topic_filter
from service.tests.helpers import isolate_settings


def make_point(topic="sensors/lab1/temperature", timestamp=1.0, value=21.5, **kwargs):
    """Create a data point with sensible defaults."""
    return DataPoint(
        topic=topic,
        timestamp=timestamp,
        value=value,
        unit=kwargs.get("unit", "°C"),
        uuid=kwargs.get("uuid", "00000000-0000-0000-0000-000000000001"),
        sid=kwargs.get("sid", 0),
    )


class TopicTests(SimpleTestCase):
    """Validating and matching MQTT topic filters."""

    def test_is_finite_number(self):
        """Only the numbers a float can hold are finite numbers; an integer that is too large raises no error."""
        for number in (0, -1, 1700000000.5, 10**300):
            self.assertTrue(is_finite_number(number), number)
        for other in (None, True, "1", [1], float("nan"), float("inf"), float("-inf"), 10**400, -(10**400)):
            self.assertFalse(is_finite_number(other), other)

    def test_json_safe(self):
        """Non-finite floats become None, everything else is passed through."""
        for value in (math.nan, math.inf, -math.inf):
            self.assertIsNone(json_safe(value))
        for passed in (1, 1.5, "on", True, None):
            self.assertEqual(json_safe(passed), passed)

    def test_validate_topic_filter(self):
        """Wildcards must occupy entire levels and '#' must be last."""
        for topic_filter in ("a", "a/b", "#", "+", "a/+/c", "a/#", "+/+/#", "/"):
            validate_topic_filter(topic_filter)
        for topic_filter in ("", "a/#/b", "a#", "a/b#", "a+/b", "a/+b", "a\x00b", "a" * 65536):
            with self.assertRaises(ValueError, msg=topic_filter):
                validate_topic_filter(topic_filter)

    def test_topic_matches(self):
        """MQTT matching rules incl. the parent level of '#' and topics starting with '$'."""
        cases = [
            ("a/b", "a/b", True),
            ("a/b", "a/c", False),
            ("a/+", "a/b", True),
            ("a/+", "a/b/c", False),
            ("a/+", "a", False),
            ("+/b", "a/b", True),
            ("a/#", "a", True),
            ("a/#", "a/b/c", True),
            ("a/#", "b/c", False),
            ("#", "a/b", True),
            ("#", "$SYS/load", False),
            ("+/load", "$SYS/load", False),
            ("$SYS/#", "$SYS/load", True),
            ("a/b/c", "a/b", False),
        ]
        for topic_filter, topic, expected in cases:
            self.assertEqual(topic_matches(topic_filter, topic), expected, msg=(topic_filter, topic))


class ChannelTests(SimpleTestCase):
    """The per-channel state."""

    def test_as_dict(self):
        """Points and channels are converted to JSON-safe dicts."""
        point = make_point(value=math.nan)
        self.assertIsNone(point.as_dict()["value"])
        self.assertEqual(make_point().as_dict()["value"], 21.5)
        channel = Channel("a", history_size=2)
        channel.add(point)
        self.assertEqual(
            channel.as_dict(),
            {
                "topic": "a",
                "uuid": point.uuid,
                "sid": 0,
                "unit": "°C",
                "value": None,
                "timestamp": 1.0,
                "message_count": 1,
                "rate": None,
            },
        )

    def test_rate_and_history(self):
        """The rate is a moving average of the timestamp intervals, the history a ring buffer."""
        channel = Channel("a", history_size=2)

        def rate() -> float:
            assert channel.rate is not None
            return channel.rate

        self.assertIsNone(channel.rate)
        channel.add(make_point(timestamp=10.0))
        self.assertIsNone(channel.rate)
        channel.add(make_point(timestamp=11.0))
        self.assertAlmostEqual(rate(), 1.0)
        channel.add(make_point(timestamp=11.0))  # Duplicate timestamps do not change the estimate
        self.assertAlmostEqual(rate(), 1.0)
        channel.add(make_point(timestamp=11.5, value=3, unit="V", sid=2))
        self.assertAlmostEqual(rate(), 1 / 0.9)
        self.assertEqual(channel.message_count, 4)
        self.assertEqual([point.timestamp for point in channel.history], [11.0, 11.5])
        self.assertEqual((channel.last_value, channel.unit, channel.sid), (3, "V", 2))

    def test_rate_of_extreme_timestamps(self):
        """Timestamps too far apart or too close for a finite rate give no rate, and the next ones a rate again."""
        channel = Channel("a", history_size=3)
        for timestamp in (-1e308, 1e308, 1.5e308):  # The first difference overflows
            channel.add(make_point(timestamp=timestamp))
        self.assertEqual(channel.rate, 1 / 5e307)
        json.dumps(channel.as_dict(), allow_nan=False)
        channel = Channel("a", history_size=3)
        for timestamp in (0.0, 1e-310):
            channel.add(make_point(timestamp=timestamp))
        self.assertIsNone(channel.rate)
        json.dumps(channel.as_dict(), allow_nan=False)


class HubTests(SimpleTestCase):
    """Publishing and subscribing."""

    def setUp(self):
        self.hub = LiveDataHub(history_size=3, queue_size=2)

    def test_invalid_sizes(self):
        """Sizes must be positive."""
        with self.assertRaises(ValueError):
            LiveDataHub(history_size=0)
        with self.assertRaises(ValueError):
            LiveDataHub(queue_size=0)

    def test_channels(self):
        """Channels are created on first publish and can be filtered."""
        self.hub.publish(make_point("b/x"))
        self.hub.publish(make_point("a/x"))
        self.hub.publish(make_point("a/x", timestamp=2.0))
        self.assertEqual(self.hub.channel_count, 2)
        self.assertEqual([channel.topic for channel in self.hub.channels()], ["a/x", "b/x"])
        self.assertEqual([channel.topic for channel in self.hub.channels(["b/#"])], ["b/x"])
        self.assertEqual(self.hub.channels(["a/x"])[0].message_count, 2)

    def test_channels_in_natural_order(self):
        """Channels are sorted by topic, numbers by their value; topics differing only in case keep a fixed order."""
        for topic in ("lab/pid10", "lab/pid2", "Lab/pid1", "lab/pid1"):
            self.hub.publish(make_point(topic))
        self.assertEqual(
            [channel.topic for channel in self.hub.channels()], ["Lab/pid1", "lab/pid1", "lab/pid2", "lab/pid10"]
        )

    def test_subscription_filters(self):
        """Subscribers only receive matching topics."""
        everything = self.hub.subscribe(maxsize=10)
        filtered = self.hub.subscribe(["a/+"])
        self.assertEqual(self.hub.subscriber_count, 2)
        for topic in ("a/x", "b/x", "a/x"):
            self.hub.publish(make_point(topic))
        self.assertEqual(len(everything), 3)
        self.assertEqual([point.topic for point in filtered.drain()], ["a/x", "a/x"])
        self.assertEqual(filtered.drain(), [])
        with self.assertRaises(ValueError):
            self.hub.subscribe(["a/#/b"])
        self.assertEqual(self.hub.subscriber_count, 2)

    def test_overflow_drops_oldest(self):
        """A full subscriber buffer drops the oldest point and counts it."""
        subscription = self.hub.subscribe()
        for timestamp in (1.0, 2.0, 3.0, 4.0):
            self.hub.publish(make_point(timestamp=timestamp))
        self.assertEqual(subscription.take_dropped(), 2)
        self.assertEqual(subscription.take_dropped(), 0)
        self.assertEqual([point.timestamp for point in subscription.drain()], [3.0, 4.0])

    def test_close(self):
        """Closing unsubscribes, closing twice is a no-op, the context manager closes."""
        with self.hub.subscribe() as subscription:
            self.assertEqual(self.hub.subscriber_count, 1)
        self.assertTrue(subscription.closed)
        self.assertEqual(self.hub.subscriber_count, 0)
        subscription.close()
        self.hub.unsubscribe(subscription)
        self.assertEqual(self.hub.subscriber_count, 0)

    def test_hub_close(self):
        """Closing the hub closes all subscriptions and forgets the channels."""
        subscription = self.hub.subscribe()
        self.hub.publish(make_point())
        self.hub.close()
        self.assertTrue(subscription.closed)
        self.assertEqual(self.hub.channel_count, 0)
        # Buffered points can still be consumed after closing
        self.assertEqual(len(subscription.drain()), 1)

    async def test_wait(self):
        """Waiting returns as soon as data arrives, on close or after the timeout."""
        subscription = self.hub.subscribe()
        self.assertFalse(await subscription.wait(0.001))
        loop = asyncio.get_running_loop()
        loop.call_soon(self.hub.publish, make_point())
        self.assertTrue(await subscription.wait(1))
        self.assertTrue(await subscription.wait(0))  # There is buffered data
        subscription.drain()
        loop.call_soon(subscription.close)
        self.assertTrue(await subscription.wait(1))
        self.assertTrue(await subscription.wait(0))  # Closed

    async def test_async_iteration(self):
        """The subscription is an async iterator that ends after it is closed and drained."""
        subscription = self.hub.subscribe(maxsize=10)
        self.hub.publish(make_point(timestamp=1.0))
        loop = asyncio.get_running_loop()

        def publish_and_close():
            self.hub.publish(make_point(timestamp=2.0))
            subscription.close()

        received = []
        async for point in subscription:
            received.append(point.timestamp)
            if len(received) == 1:
                loop.call_soon(publish_and_close)
        self.assertEqual(received, [1.0, 2.0])


class SingletonTests(SimpleTestCase):
    """The process-wide hub."""

    databases = {"default"}  # The effective settings read the settings page

    def setUp(self):
        isolate_settings(self)

    def tearDown(self):
        reset_hub()

    @override_settings(KRAKEN_MQTT={"history_size": 7})
    def test_get_hub(self):
        """The hub is created once with the configured history size and recreated after a reset."""
        reset_hub()
        reset_hub()  # Resetting without a hub is a no-op
        hub = get_hub()
        self.assertIs(get_hub(), hub)
        self.assertEqual(hub.history_size, 7)
        subscription = hub.subscribe()
        reset_hub()
        self.assertTrue(subscription.closed)
        self.assertIsNone(hub_module._hub)  # pylint: disable=protected-access
        self.assertIsNot(get_hub(), hub)

    @override_settings(KRAKEN_MQTT={"history_size": 3})
    def test_apply_history_size(self):
        """A changed history size is applied to the existing hub; without a hub nothing happens."""
        reset_hub()
        hub_module.apply_history_size()  # No hub yet
        self.assertIsNone(hub_module._hub)  # pylint: disable=protected-access
        hub = get_hub()
        for timestamp in range(3):
            hub.publish(make_point(timestamp=float(timestamp)))
        with override_settings(KRAKEN_MQTT={"history_size": 2}):
            hub_module.apply_history_size()
        self.assertEqual(hub.history_size, 2)
        channel = hub.channels()[0]
        self.assertEqual([point.timestamp for point in channel.history], [1.0, 2.0])
        hub.publish(make_point(topic="other", timestamp=5.0))
        self.assertEqual(hub.channels(["other"])[0].history.maxlen, 2)


class HistorySizeTests(SimpleTestCase):
    """Changing the history size of a hub."""

    def test_set_history_size(self):
        """Growing keeps all points, shrinking drops the oldest; the size must be positive."""
        hub = LiveDataHub(history_size=2)
        for timestamp in range(3):
            hub.publish(make_point(timestamp=float(timestamp)))
        hub.set_history_size(4)
        channel = hub.channels()[0]
        self.assertEqual((channel.history_size, channel.history.maxlen), (4, 4))
        self.assertEqual([point.timestamp for point in channel.history], [1.0, 2.0])
        hub.set_history_size(1)
        self.assertEqual([point.timestamp for point in channel.history], [2.0])
        with self.assertRaises(ValueError):
            hub.set_history_size(0)
