"""Tests of the live data API."""

import json
import math
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from realtime import snapshots, views
from realtime.hub import get_hub, reset_hub
from realtime.presence import PresenceRegistry
from realtime.tests.test_hub import make_point
from realtime.topics import MAX_TOPIC_FILTERS
from service.models import User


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


class AuthTests(ViewTestCase):
    """All endpoints require a logged-in user."""

    async def test_anonymous(self):
        """Anonymous users get a 401 JSON error."""
        urls = [reverse(f"realtime:{name}") for name in ("channels", "history", "devices", "status")]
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
        for name in ("channels", "history"):
            response = await self.async_client.get(reverse(f"realtime:{name}"), {"topic": "a/#/b"})
            self.assertEqual(response.status_code, 400, msg=name)
            self.assertIn("details", response.json())
        topics = [f"t{i}" for i in range(MAX_TOPIC_FILTERS + 1)]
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
        self.assertEqual(data[0]["sids"], [0, 0])
        self.assertNotIn("value", data[0])
        response = await self.async_client.get(reverse("realtime:history"), {"since": "1.2"})
        self.assertEqual([channel["timestamps"] for channel in response.json()], [[2.0], [1.5]])
        self.assertEqual([channel["sids"] for channel in response.json()], [[0], [1]])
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

    async def test_status_details_for_admins_only(self):
        """Only admins get the brokers and the last error; the other users get the state alone."""
        await self.async_client.aforce_login(self.user)
        details = {"broker": "broker.example.com:1883", "brokers": ["broker.example.com:1883"], "last_error": "refused"}
        state = {"state": "disconnected", "connected": False, "topics": ["#"]}
        with mock.patch.object(snapshots, "get_listener_status", return_value=state | details):
            response = await self.async_client.get(reverse("realtime:status"))
            data = response.json()
            self.assertEqual((data["state"], data["broker"], data["brokers"]), ("disconnected", None, []))
            self.assertIsNone(data["last_error"])
            self.assertTrue(data["message"])
            self.assertNotContains(response, "broker.example.com")
            self.user.is_superuser = True
            await self.user.asave()
            response = await self.async_client.get(reverse("realtime:status"))
            self.assertEqual(response.json(), state | details | {"channels": 0, "subscribers": 0})
