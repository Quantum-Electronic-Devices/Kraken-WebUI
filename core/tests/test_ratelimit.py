"""Tests of the rate limit and the stalling gate in memory."""

import asyncio

from django.test import SimpleTestCase

from core.ratelimit import RateLimit, StallGate


class RateLimitTests(SimpleTestCase):
    """At most `limit` hits per key within the sliding window."""

    def setUp(self):
        self.now = 1000.0
        self.limit = RateLimit(2, 60, clock=lambda: self.now)

    def test_limit(self):
        """The third hit within the window is refused, per key; the window slides."""
        self.assertTrue(self.limit.hit("a"))
        self.now += 10
        self.assertTrue(self.limit.hit("a"))
        self.assertFalse(self.limit.hit("a"))
        self.assertTrue(self.limit.hit("b"))
        self.now += 50  # The first hit of "a" is out of the window now
        self.assertTrue(self.limit.hit("a"))
        self.assertFalse(self.limit.hit("a"))

    def test_old_keys_are_forgotten(self):
        """Keys without hits in the window are dropped; reset() forgets everything."""
        self.limit.hit("a")
        self.now += 61
        self.limit.hit("b")
        self.assertEqual(list(self.limit._hits), ["b"])  # pylint: disable=protected-access
        self.limit.hit("b")
        self.assertFalse(self.limit.hit("b"))
        self.limit.reset()
        self.assertTrue(self.limit.hit("b"))

    def test_default_clock(self):
        """The monotonic clock is used by default."""
        self.assertTrue(RateLimit(1, 1).hit("a"))


class StallGateTests(SimpleTestCase):
    """One caller per key and interval: a faster one waits, and of a burst only the latest passes."""

    def setUp(self):
        self.now = 1000.0
        self.slept: list[float] = []

        async def sleep(seconds):
            # Until a moment in time, so that callers waiting at once wait at the same time, like with a real clock
            until = self.now + seconds
            self.slept.append(seconds)
            await asyncio.sleep(0)  # Let the other callers run meanwhile
            self.now = max(self.now, until)

        self.gate = StallGate(1.0, clock=lambda: self.now, sleep=sleep)

    def test_waits(self):
        """A caller right after another waits until the interval is over, then passes; another key does not wait."""

        async def run():
            self.assertEqual(await self.gate.wait("ip:a", "user:alice"), 0)
            self.now += 0.25
            self.assertEqual(await self.gate.wait("ip:b", "user:bob"), 0)
            self.assertEqual(await self.gate.wait("ip:c", "user:alice"), 0.75)  # The same user from elsewhere

        asyncio.run(run())
        self.assertEqual(self.slept, [0.75])

    def test_latest_of_a_burst(self):
        """Of three quick callers with the same key the middle one is dropped; the latest passes after the interval."""

        async def run():
            first = await self.gate.wait("ip:a")
            return first, *await asyncio.gather(self.gate.wait("ip:a"), self.gate.wait("ip:a"))

        self.assertEqual(asyncio.run(run()), (0, None, 1.0))

    def test_dropped_caller_gives_up_its_other_keys(self):
        """A caller replaced on one key no longer holds its other keys, so they do not keep anybody waiting."""

        async def run():
            await self.gate.wait("ip:a", "user:alice")
            dropped, passed = await asyncio.gather(
                self.gate.wait("ip:a", "user:alice"), self.gate.wait("ip:a", "user:bob")
            )
            self.assertEqual(self.gate._waiting, {})  # pylint: disable=protected-access
            return dropped, passed

        self.assertEqual(asyncio.run(run()), (None, 1.0))

    def test_cancelled_caller_gives_up_its_keys(self):
        """A caller cancelled while it waits, e.g. because its client is gone, leaves no key behind."""
        gate = StallGate(1.0, clock=lambda: self.now)  # The real sleep, which is cancelled

        async def run():
            await gate.wait("ip:a", "user:alice")
            waiting = asyncio.ensure_future(gate.wait("ip:a", "user:bob"))
            await asyncio.sleep(0)  # Let it start to wait
            self.assertEqual(set(gate._waiting), {"ip:a", "user:bob"})  # pylint: disable=protected-access
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting

        asyncio.run(run())
        self.assertEqual(gate._waiting, {})  # pylint: disable=protected-access

    def test_old_keys_are_forgotten(self):
        """The keys whose last caller passed more than an interval ago are dropped from memory."""

        async def run():
            await self.gate.wait("ip:a")
            self.now += 5
            await self.gate.wait("ip:b")

        asyncio.run(run())
        self.assertEqual(list(self.gate._passed), ["ip:b"])  # pylint: disable=protected-access
        self.gate.reset()
        self.assertEqual(self.gate._passed, {})  # pylint: disable=protected-access

    def test_waiting_blocks_nothing_else(self):
        """With the real clock, a waiting caller lets other work of the event loop run meanwhile."""
        gate = StallGate(0.05)
        order = []

        async def caller():
            await gate.wait("ip:a")
            order.append("first")
            await gate.wait("ip:a")
            order.append("second")

        async def other():
            await asyncio.sleep(0.01)
            order.append("other")

        async def run():
            await asyncio.gather(caller(), other())

        asyncio.run(run())
        self.assertEqual(order, ["first", "other", "second"])
