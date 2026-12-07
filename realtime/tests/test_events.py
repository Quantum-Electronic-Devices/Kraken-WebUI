"""Tests of the change notifications of the live state."""

from django.test import SimpleTestCase

from realtime import events


class EventsTests(SimpleTestCase):
    """Adding, removing and calling the listeners."""

    def test_notify(self):
        """Every listener is called with the stream; a failing one is logged and does not stop the others."""
        calls: list[str] = []

        def failing(stream):
            raise RuntimeError(stream)

        events.add_listener(failing)
        events.add_listener(calls.append)
        try:
            with self.assertLogs("realtime.events", level="ERROR"):
                events.notify(events.STATUS)
            self.assertEqual(calls, ["status"])
        finally:
            events.remove_listener(failing)
            events.remove_listener(calls.append)
        events.remove_listener(calls.append)  # Unknown: a no-op
        events.notify(events.DEVICES)
        self.assertEqual(calls, ["status"])

    def test_logs_stream(self):
        """The logs of a node have their own stream."""
        self.assertEqual(events.logs_stream("abc"), "logs:abc")
