"""Tests of the Server-Sent Events streams ending with their session (realtime.sessions)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from unittest import mock

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # For the type hints
from django.contrib.sessions.models import Session
from django.http import StreamingHttpResponse
from django.test import AsyncClient, TestCase
from django.urls import reverse
from django.utils import timezone

from configdb import views as config_views
from configdb.changes import reset_change_hub
from realtime import consumers, sessions, views
from realtime.hub import get_hub, reset_hub


class StreamSessionTests(TestCase):
    """The streams of a logged-in user, with a fresh hub and no MQTT listener or watcher."""

    # Created in setUpTestData()
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("alice", password="secret")

    def setUp(self):
        for reset in (reset_hub, reset_change_hub):
            reset()
            self.addCleanup(reset)
        for patcher in (
            mock.patch.object(views, "ensure_listener_started"),
            mock.patch.object(config_views, "ensure_watcher_started"),
            mock.patch.multiple(views, BATCH_INTERVAL=0.01, KEEPALIVE_INTERVAL=0.05),
            mock.patch.multiple(config_views, KEEPALIVE_INTERVAL=0.05, STATUS_TIMEOUT=0.01),
            mock.patch.object(consumers, "SESSION_CHECK_DELAY", 0.0),
            # The checks use the database connection of the test, which is inside the transaction of the test.
            mock.patch("channels.db.close_old_connections"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def open_stream(self, client=None, name="realtime:stream"):
        """
        Open the stream with the client, by default a new one that logs in, and consume the retry field. Returns the
        client and the content.
        """
        if client is None:
            client = AsyncClient()
            await client.aforce_login(self.user)
        response = await client.get(reverse(name))
        self.assertEqual(response.status_code, 200)
        assert isinstance(response, StreamingHttpResponse)
        content = response.streaming_content
        assert isinstance(content, AsyncIterator)
        self.assertTrue((await anext(content)).startswith(b"retry: "))
        return client, content

    async def assert_ended(self, content):
        """The stream ends: it sends no more than its start (the retry field) and the keepalive comments."""
        async with asyncio.timeout(3):
            async for chunk in content:
                self.assertIn(chunk, (b"retry: 5000\n\n", b": keepalive\n\n"))

    def save_user(self):
        """Save the user and run the on-commit callbacks, in the thread of the database connection of the test."""

        @sync_to_async
        def save():
            with self.captureOnCommitCallbacks(execute=True):
                self.user.save()

        return save()

    async def test_logout(self):
        """Logging out ends the streams of that session only, of the live data and of the configuration."""
        client, content = await self.open_stream()
        _, config_content = await self.open_stream(client, "configdb:stream")
        self.assertEqual(
            await anext(config_content),
            b'event: status\ndata: {"live":false,"reason":"Connecting to ' b'the configuration database."}\n\n',
        )
        _, other_session = await self.open_stream()
        self.assertEqual(get_hub().subscriber_count, 2)
        await client.post(reverse("logout"))
        await self.assert_ended(content)
        await self.assert_ended(config_content)
        self.assertEqual(get_hub().subscriber_count, 1)
        self.assertEqual(await anext(other_session), b": keepalive\n\n")
        await other_session.aclose()

    async def test_user_changed(self):
        """A deactivated user loses the streams; a save that keeps the session valid does not."""
        _, content = await self.open_stream()
        await self.save_user()
        self.assertEqual(await anext(content), b": keepalive\n\n")
        self.assertEqual(await anext(content), b": keepalive\n\n")
        self.user.is_active = False
        await self.save_user()
        await self.assert_ended(content)
        self.assertEqual(get_hub().subscriber_count, 0)

    async def test_new_password(self):
        """A new password ends the streams of the other sessions; the session stays in the store for its requests."""
        client, content = await self.open_stream()
        session_key = client.cookies[settings.SESSION_COOKIE_NAME].value
        self.user.set_password("changed")
        await self.save_user()
        await self.assert_ended(content)
        self.assertTrue(await Session.objects.filter(session_key=session_key).aexists())

    async def test_deleted_user(self):
        """Deleting the user ends the streams."""
        _, content = await self.open_stream()

        @sync_to_async
        def delete():
            with self.captureOnCommitCallbacks(execute=True):
                self.user.delete()

        await delete()
        await self.assert_ended(content)

    async def test_session_expires(self):
        """The session is checked again when it expires, and the stream ends with it."""
        client = AsyncClient()
        await client.aforce_login(self.user)
        rows = Session.objects.filter(session_key=client.cookies[settings.SESSION_COOKIE_NAME].value)
        await rows.aupdate(expire_date=timezone.now() + timedelta(seconds=0.3))
        _, content = await self.open_stream(client)
        await self.assert_ended(content)

    async def test_session_deleted(self):
        """A stream whose session is gone when it starts, e.g. after a logout during the request, ends at once."""
        session = (self.user.pk, "gone")
        async with asyncio.timeout(3):
            chunks = [chunk async for chunk in views.event_stream((), session)]
        self.assertEqual(set(chunks) - {": keepalive\n\n"}, {"retry: 5000\n\n"})

    async def test_stopped(self):
        """Nothing happens after the stream is over, also if the event loop is closed, e.g. at the shutdown."""
        end = mock.Mock()
        watch = sessions.SessionWatch(self.user.pk, "gone", end)
        watch.start()
        watch.stop()
        watch.end()
        watch.check_soon()
        await asyncio.sleep(0.01)
        with mock.patch.object(watch, "_loop") as loop:
            loop.is_closed.return_value = True
            watch.check_soon()
        loop.call_soon_threadsafe.assert_not_called()
        end.assert_not_called()
        with sessions._watches_lock:  # pylint: disable=protected-access
            self.assertEqual(sessions._watches, set())  # pylint: disable=protected-access
