"""Tests of the rate limit in memory."""

from django.test import SimpleTestCase

from core.ratelimit import RateLimit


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
