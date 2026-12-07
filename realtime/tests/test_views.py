"""Tests of the live data API incl. the Server-Sent Events stream."""

import asyncio
import json
import math
from collections.abc import AsyncIterator
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # For the type hints
from django.http import StreamingHttpResponse
from django.test import TestCase
from django.urls import reverse

from realtime import hub as hub_module
from realtime import snapshots, views
from realtime.hub import LiveDataHub, get_hub, reset_hub
from realtime.presence import PresenceRegistry
from realtime.tests.test_hub import make_point


def parse_events(chunk):
    """Parse a chunk of Server-Sent Events into a list of (event, data) tuples."""
    events = []
    for block in chunk.decode().strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append((fields["event"], json.loads(fields["data"])))
    return events


class ViewTestCase(TestCase):
    """Common setup: a logged-in user, a fresh hub and no MQTT listener."""

    # Created in setUpTestData()
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("alice", password="secret")

    def setUp(self):
        reset_hub()
        self.addCleanup(reset_hub)
        patcher = mock.patch.object(views, "ensure_listener_started")
        self.ensure_listener_started = patcher.start()
        self.addCleanup(patcher.stop)
        timing = mock.patch.multiple(views, BATCH_INTERVAL=0.01, KEEPALIVE_INTERVAL=0.05)
        timing.start()
        self.addCleanup(timing.stop)


class AuthTests(ViewTestCase):
    """All endpoints require a logged-in user."""

    async def test_anonymous(self):
        """Anonymous users get a 401 JSON error."""
        urls = [reverse(f"realtime:{name}") for name in ("stream", "channels", "history", "devices", "status")]
        urls.append(reverse("realtime:node_logs", args=["4a7c2b8e-0000-4000-8000-000000000001"]))
        for name in urls:
            response = await self.async_client.get(name)
            self.assertEqual(response.status_code, 401, msg=name)
            self.assertEqual(response.json(), {"error": "Authentication required."})
        self.ensure_listener_started.assert_not_called()

    async def test_methods(self):
        """Only GET is allowed."""
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(reverse("realtime:channels"))
        self.assertEqual(response.status_code, 405)


class JsonViewTests(ViewTestCase):
    """The channels, history and status endpoints."""

    async def login_and_publish(self):
        """Log in and publish some data."""
        await self.async_client.aforce_login(self.user)
        hub = get_hub()
        hub.publish(make_point("lab/a", timestamp=1.0, value=1.5))
        hub.publish(make_point("lab/a", timestamp=2.0, value=math.nan))
        hub.publish(make_point("lab/b", timestamp=1.5, value=3, unit="V", sid=1))

    async def test_channels(self):
        """All channels with their latest value, NaN encoded as null."""
        await self.login_and_publish()
        response = await self.async_client.get(reverse("realtime:channels"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual([channel["topic"] for channel in data], ["lab/a", "lab/b"])
        self.assertIsNone(data[0]["value"])
        self.assertEqual(data[0]["rate"], 1.0)
        self.assertEqual(data[1]["unit"], "V")
        response = await self.async_client.get(reverse("realtime:channels"), {"topic": "lab/+/x"})
        self.assertEqual(response.json(), [])
        self.ensure_listener_started.assert_called()

    async def test_invalid_topic_filters(self):
        """Invalid or too many filters are rejected."""
        await self.login_and_publish()
        for name in ("stream", "channels", "history"):
            response = await self.async_client.get(reverse(f"realtime:{name}"), {"topic": "a/#/b"})
            self.assertEqual(response.status_code, 400, msg=name)
            self.assertIn("details", response.json())
        topics = [f"t{i}" for i in range(views.MAX_TOPIC_FILTERS + 1)]
        response = await self.async_client.get(reverse("realtime:channels"), {"topic": topics})
        self.assertEqual(response.status_code, 400)

    async def test_history(self):
        """The buffered points in columns, optionally filtered by topic and time."""
        await self.login_and_publish()
        response = await self.async_client.get(reverse("realtime:history"), {"topic": ["lab/a", "lab/a"]})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["topic"], "lab/a")
        self.assertEqual(data[0]["timestamps"], [1.0, 2.0])
        self.assertEqual(data[0]["values"], [1.5, None])
        self.assertNotIn("value", data[0])
        response = await self.async_client.get(reverse("realtime:history"), {"since": "1.2"})
        self.assertEqual([channel["timestamps"] for channel in response.json()], [[2.0], [1.5]])
        response = await self.async_client.get(reverse("realtime:history"), {"since": "yesterday"})
        self.assertEqual(response.status_code, 400)

    async def test_devices(self):
        """The presence registry of the listener, or empty lists without a listener."""
        await self.async_client.aforce_login(self.user)
        with mock.patch.object(snapshots, "get_presence", return_value=None):
            response = await self.async_client.get(reverse("realtime:devices"))
        self.assertEqual(response.json(), {"nodes": [], "hosts": [], "devices": []})
        registry = PresenceRegistry()
        node = "00000000-0000-0000-0000-000000000000"
        registry.handle(f"nodes/{node}/online", b"true")
        with mock.patch.object(snapshots, "get_presence", return_value=registry):
            response = await self.async_client.get(reverse("realtime:devices"))
        self.assertEqual(
            response.json(),
            {
                "nodes": [
                    {
                        "node_id": node,
                        "online": True,
                        "label": None,
                        "hostname": None,
                        "address": None,
                        "version": None,
                        "started": None,
                    }
                ],
                "hosts": [],
                "devices": [],
            },
        )
        self.ensure_listener_started.assert_called()

    async def test_node_logs(self):
        """The logs of a node, or null lists without a listener or logs."""
        await self.async_client.aforce_login(self.user)
        node = "4a7c2b8e-0000-4000-8000-000000000001"
        url = reverse("realtime:node_logs", args=[node])
        with mock.patch.object(snapshots, "get_presence", return_value=None):
            response = await self.async_client.get(url)
        no_logs = {"critical": None, "error": None, "warning": None, "info": None, "debug": None}
        self.assertEqual(response.json(), {"node_id": node} | no_logs)
        registry = PresenceRegistry()
        entry = {"timestamp": 1.5, "level": "ERROR", "logger": "managers", "message": "Failed", "exception": None}
        registry.handle(f"nodes/{node}/logs/error", json.dumps([entry]))
        with mock.patch.object(snapshots, "get_presence", return_value=registry):
            response = await self.async_client.get(url)
        self.assertEqual(response.json(), {"node_id": node} | no_logs | {"error": [entry]})
        self.ensure_listener_started.assert_called()
        response = await self.async_client.get("/api/live/nodes/not-a-uuid/logs/")
        self.assertEqual(response.status_code, 404)

    async def test_status(self):
        """The listener state plus the hub statistics."""
        await self.login_and_publish()
        response = await self.async_client.get(reverse("realtime:status"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["state"], "stopped")
        self.assertFalse(data["connected"])
        self.assertEqual((data["channels"], data["subscribers"]), (2, 0))


class StreamTests(ViewTestCase):
    """The Server-Sent Events stream."""

    async def open_stream(self, params=None):
        """Log in, open the stream and consume the retry field."""
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get(reverse("realtime:stream"), params or {})
        self.assertEqual(response.status_code, 200)
        assert isinstance(response, StreamingHttpResponse)
        content = response.streaming_content
        assert isinstance(content, AsyncIterator)
        self.assertEqual(await anext(content), f"retry: {views.RETRY_MILLISECONDS}\n\n".encode())
        return response, content

    async def test_headers(self):
        """The response is an uncached, unbuffered event stream."""
        response, content = await self.open_stream()
        self.assertEqual(response["Content-Type"], "text/event-stream")
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        self.ensure_listener_started.assert_called_once()
        await content.aclose()

    async def test_batching_and_filters(self):
        """Points arriving during the batch interval are sent as one event, other topics are filtered out."""
        _, content = await self.open_stream({"topic": ["lab/+"]})
        hub = get_hub()
        self.assertEqual(hub.subscriber_count, 1)
        hub.publish(make_point("lab/a", timestamp=1.0, value=math.inf))
        hub.publish(make_point("other/a", timestamp=1.0))
        asyncio.get_running_loop().call_later(0.001, hub.publish, make_point("lab/b", timestamp=2.0))
        events = parse_events(await anext(content))
        self.assertEqual(len(events), 1)
        event, data = events[0]
        self.assertEqual(event, "data")
        self.assertEqual([point["topic"] for point in data], ["lab/a", "lab/b"])
        self.assertEqual(
            data[0],
            {
                "topic": "lab/a",
                "timestamp": 1.0,
                "value": None,
                "unit": "°C",
                "uuid": "00000000-0000-0000-0000-000000000001",
                "sid": 0,
            },
        )
        await content.aclose()

    async def test_keepalive(self):
        """A comment is sent if there is no data."""
        _, content = await self.open_stream()
        self.assertEqual(await anext(content), b": keepalive\n\n")
        get_hub().publish(make_point())
        self.assertEqual(parse_events(await anext(content))[0][0], "data")
        self.assertEqual(await anext(content), b": keepalive\n\n")
        await content.aclose()

    async def test_overflow(self):
        """If the browser cannot keep up, the oldest points are dropped and the client is told."""
        hub_module._hub = LiveDataHub(history_size=10, queue_size=2)  # pylint: disable=protected-access
        _, content = await self.open_stream()
        for timestamp in (1.0, 2.0, 3.0):
            get_hub().publish(make_point(timestamp=timestamp))
        events = parse_events(await anext(content))
        self.assertEqual(events[0], ("overflow", {"dropped": 1}))
        self.assertEqual(events[1][0], "data")
        self.assertEqual([point["timestamp"] for point in events[1][1]], [2.0, 3.0])
        await content.aclose()

    async def test_disconnect_cancels(self):
        """A client disconnect cancels the stream, which unsubscribes from the hub."""
        _, content = await self.open_stream()
        task = asyncio.create_task(anext(content))
        await asyncio.sleep(0.001)
        self.assertEqual(get_hub().subscriber_count, 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(get_hub().subscriber_count, 0)

    async def test_aclose_unsubscribes(self):
        """Closing the generator unsubscribes from the hub."""
        stream = views.event_stream(())
        await anext(stream)
        self.assertEqual(get_hub().subscriber_count, 1)
        await stream.aclose()
        self.assertEqual(get_hub().subscriber_count, 0)

    async def test_hub_closed(self):
        """The stream ends if the hub is closed, e.g. on shutdown."""
        _, content = await self.open_stream()
        asyncio.get_running_loop().call_later(0.001, get_hub().close)
        with self.assertRaises(StopAsyncIteration):
            await anext(content)
