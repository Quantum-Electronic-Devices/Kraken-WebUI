"""Tests of the response of the Server-Sent Events streams."""

from unittest import mock

from django.test import SimpleTestCase

from core import sse


async def events():
    """Generate one event."""
    yield "event: reset\ndata: {}\n\n"


class EventStreamResponseTests(SimpleTestCase):
    """The response streams the events, uncached and unbuffered, and ends with the server."""

    async def test_response(self):
        """The events are streamed as ``text/event-stream`` and the shutdown handlers are installed."""
        with mock.patch.object(sse, "install_shutdown_handlers") as install_shutdown_handlers:
            response = sse.event_stream_response(events())
        install_shutdown_handlers.assert_called_once_with()
        self.assertTrue(response.streaming)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/event-stream")
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        self.assertEqual([chunk async for chunk in response], [b"event: reset\ndata: {}\n\n"])
