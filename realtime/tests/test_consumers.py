"""Tests of the WebSocket endpoint that pushes the live state (realtime.consumers), through the ASGI application."""

import asyncio
import functools
import inspect
import json
import math
import time
import uuid
from datetime import timedelta
from importlib import import_module
from unittest import mock

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_out
from django.contrib.sessions.models import Session
from django.test import AsyncClient, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from config.asgi import application
from configdb import repository
from configdb.changes import change_event, get_change_hub, reset_change_hub, reset_event, status_event
from configdb.repository import DatabaseUnavailable
from realtime import consumers, events
from realtime import hub as hub_module
from realtime import snapshots
from realtime.hub import LiveDataHub, get_hub, reset_hub
from realtime.presence import PresenceRegistry
from realtime.tests.communicator import WebsocketCommunicator
from realtime.tests.test_hub import make_point
from realtime.tests.test_presence import NO_LOGS, NODE, info, log_entry, logs
from realtime.topics import MAX_TOPIC_FILTERS
from service import password_change, verification
from service.models import User
from service.users import record_change

ORIGIN = (b"origin", b"http://localhost:8000")
HOST = (b"host", b"localhost:8000")


class SocketTestCase(TestCase):
    """A logged-in user, a fresh hub, a presence registry and no MQTT listener."""

    # Created in setUpTestData()
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("alice", password="secret")

    def setUp(self):
        reset_hub()
        self.addCleanup(reset_hub)
        self.registry = PresenceRegistry(on_change=events.notify)
        patcher = mock.patch.object(consumers, "ensure_listener_started")
        self.ensure_listener_started = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(consumers, "ensure_monitor_started")
        self.ensure_monitor_started = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(repository, "get_repository")
        self.get_repository = patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(snapshots, "get_presence", return_value=self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)
        timing = mock.patch.multiple(consumers, CHANNELS_INTERVAL=0.2, UPDATE_INTERVAL=0.05)
        timing.start()
        self.addCleanup(timing.stop)
        self.communicators = []
        # The connections use the database connection of the test, which is inside the transaction of the test.
        patcher = mock.patch("channels.db.close_old_connections")
        patcher.start()
        self.addCleanup(patcher.stop)

    def __init_subclass__(cls, **kwargs):
        """Close the connections a test opened at its end, on its event loop."""
        super().__init_subclass__(**kwargs)
        for name, test in list(vars(cls).items()):
            if name.startswith("test_") and inspect.iscoroutinefunction(test):
                setattr(cls, name, cls._closing_connections(test))

    @staticmethod
    def _closing_connections(test):
        @functools.wraps(test)
        async def wrapper(self):
            try:
                await test(self)
            finally:
                for communicator in self.communicators:
                    await communicator.disconnect()

        return wrapper

    def save_user(self):
        """Save the user and run the on-commit callbacks, in the thread of the database connection of the test."""

        @sync_to_async
        def save():
            with self.captureOnCommitCallbacks(execute=True):
                self.user.save()

        return save()

    async def session_key(self):
        """Log in with a new client and return the key of its session."""
        client = AsyncClient()
        await client.aforce_login(self.user)
        return client.cookies[settings.SESSION_COOKIE_NAME].value

    async def connect(self, session_key=None, headers=(ORIGIN, HOST)):
        """
        Open a connection, with the session cookie if a key is given, and receive the hello of a logged-in user. Returns
        the communicator.
        """
        headers = list(headers)
        if session_key is not None:
            headers.append((b"cookie", f"{settings.SESSION_COOKIE_NAME}={session_key}".encode()))
        communicator = WebsocketCommunicator(application, "/ws/live/", headers=headers)
        self.communicators.append(communicator)
        self.assertTrue(await communicator.connect())
        if session_key is not None:
            self.assertEqual((await self.receive(communicator))["type"], "hello")
        return communicator

    async def login_and_connect(self):
        """Log in and open a connection."""
        return await self.connect(await self.session_key())

    async def subscribe(self, communicator, *streams, kind="subscribe"):
        """Send a subscribe (or unsubscribe) request."""
        await communicator.send_json_to({"type": kind, "streams": list(streams)})

    async def receive(self, communicator, timeout=1):
        """Receive the next message."""
        return await communicator.receive_json_from(timeout)

    async def assert_closed(self, communicator, code):
        """The server closes the connection with the code."""
        message = await communicator.receive_output(3)
        self.assertEqual(message, {"type": "websocket.close", "code": code})


class AuthTests(SocketTestCase):
    """Only logged-in users from an allowed origin get the live state."""

    async def test_anonymous(self):
        """A connection without a session is accepted and closed at once with 4401, the 401 of the JSON API."""
        communicator = await self.connect()
        await self.assert_closed(communicator, consumers.UNAUTHORIZED)
        self.ensure_listener_started.assert_not_called()

    async def test_hello(self):
        """
        The first message names the user of the connection, so a page can tell whether the user changed, and has the
        server time, from which the pages take the offset of their clock.
        """
        before = time.time()
        communicator = WebsocketCommunicator(
            application,
            "/ws/live/",
            headers=[ORIGIN, HOST, (b"cookie", f"{settings.SESSION_COOKIE_NAME}={await self.session_key()}".encode())],
        )
        self.communicators.append(communicator)
        self.assertTrue(await communicator.connect())
        hello = await self.receive(communicator)
        self.assertEqual(hello, {"type": "hello", "user": str(self.user.pk), "time": hello["time"]})
        self.assertTrue(before <= hello["time"] <= time.time())

    async def test_below_sub_path(self):
        """
        Served from a sub-path (KRAKEN_URL_PREFIX), the connection is routed whether the proxy forwards the full path
        or strips the sub-path, also with the root path of uvicorn (which adds it in front of the path it got).
        """
        cookie = (b"cookie", f"{settings.SESSION_COOKIE_NAME}={await self.session_key()}".encode())
        with override_settings(FORCE_SCRIPT_NAME="/kraken"):
            for path, root_path in (
                ("/kraken/ws/live/", ""),
                ("/ws/live/", ""),
                ("/kraken/kraken/ws/live/", "/kraken"),
                ("/kraken/ws/live/", "/kraken"),
            ):
                with self.subTest(path=path, root_path=root_path):
                    communicator = WebsocketCommunicator(application, path, [ORIGIN, HOST, cookie], root_path)
                    self.communicators.append(communicator)
                    self.assertTrue(await communicator.connect())
                    hello = await self.receive(communicator)
                    self.assertEqual((hello["type"], hello["user"]), ("hello", str(self.user.pk)))

    async def test_origin(self):
        """Handshakes from other origins, or without an origin, are refused before the consumer sees them."""
        session_key = await self.session_key()
        for headers in (
            [(b"origin", b"http://evil.example.com"), HOST],
            [(b"origin", b"http://localhost:3000"), HOST],  # Another web application on the same host
            [HOST],
        ):
            headers.append((b"cookie", f"{settings.SESSION_COOKIE_NAME}={session_key}".encode()))
            communicator = WebsocketCommunicator(application, "/ws/live/", headers=headers)
            self.assertFalse(await communicator.connect(), headers)
        self.ensure_listener_started.assert_not_called()

    async def test_logout(self):
        """Logging out closes the connections of that session only."""
        session_key = await self.session_key()
        communicator = await self.connect(session_key)
        other_session = await self.connect(await self.session_key())
        request = mock.Mock()
        request.session.session_key = "other"  # Not connected: the sessions are checked, they are valid
        # The signal is sent by the thread of the logout view
        await asyncio.to_thread(user_logged_out.send, sender=type(self.user), request=request, user=self.user)
        user_logged_out.send(sender=type(self.user), request=None, user=self.user)  # Nothing to close
        self.assertTrue(await communicator.receive_nothing(0.2))
        request.session.session_key = session_key
        await asyncio.to_thread(user_logged_out.send, sender=type(self.user), request=request, user=self.user)
        await self.assert_closed(communicator, consumers.UNAUTHORIZED)
        self.assertTrue(await other_session.receive_nothing(0.1))

    async def test_user_changed(self):
        """A deactivated user loses the connections; a save that keeps the session valid does not."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "status")
        await self.receive(communicator)
        await self.save_user()
        self.assertTrue(await communicator.receive_nothing(0.2))
        self.user.is_active = False
        await self.save_user()
        await self.assert_closed(communicator, consumers.UNAUTHORIZED)

    async def test_new_password(self):
        """
        A new password ends the other sessions of the user. The connection only closes: it keeps the session in the
        store for the HTTP requests of the browser, which may still be running (SessionInterrupted).
        """
        session_key = await self.session_key()
        communicator = await self.connect(session_key)
        self.user.set_password("changed")
        await self.save_user()
        await self.assert_closed(communicator, consumers.UNAUTHORIZED)
        self.assertTrue(await Session.objects.filter(session_key=session_key).aexists())
        # A new password right after the hello, while the connection still starts up, closes it as well: the connection
        # is registered before the hello
        started = asyncio.Event()
        watch = consumers.watch_config_database

        async def slow_watch(loop):
            await started.wait()
            await watch(loop)

        with mock.patch.object(consumers, "watch_config_database", slow_watch):
            communicator = await self.connect(await self.session_key())
            self.user.set_password("changed again")
            await self.save_user()
            started.set()
            await self.assert_closed(communicator, consumers.UNAUTHORIZED)

    async def test_session_expires(self):
        """The session is checked again when it expires."""
        session_key = await self.session_key()

        def soon(_session):
            """An expiry date the test need not wait for."""
            return timezone.now() + timedelta(milliseconds=20)

        with mock.patch.multiple(consumers, SESSION_CHECK_DELAY=0.0, session_expiry=soon):
            communicator = await self.connect(session_key)
            await self.subscribe(communicator, "status")
            await self.receive(communicator)
            await Session.objects.filter(session_key=session_key).aupdate(expire_date=timezone.now())
            await self.assert_closed(communicator, consumers.UNAUTHORIZED)

    async def test_session_deleted(self):
        """A session that is gone when the connection opens is checked at once."""
        session_key = await self.session_key()

        def expiry(session):
            Session.objects.filter(session_key=session.session_key).delete()

        with mock.patch.multiple(consumers, SESSION_CHECK_DELAY=0.0, session_expiry=expiry):
            communicator = await self.connect(session_key)
            await self.assert_closed(communicator, consumers.UNAUTHORIZED)


class SessionExpiryTests(TestCase):
    """When a session expires."""

    def test_database(self):
        """Sessions in the database: their expiry date, None if they are gone."""
        store = import_module("django.contrib.sessions.backends.db").SessionStore()
        store["x"] = 1
        store.create()
        row = Session.objects.get(session_key=store.session_key)
        self.assertEqual(consumers.session_expiry(store), row.expire_date)
        row.delete()
        self.assertIsNone(consumers.session_expiry(store))

    def test_other_engines(self):
        """Other engines: the latest possible date."""
        store = import_module("django.contrib.sessions.backends.signed_cookies").SessionStore()
        with mock.patch.object(store, "get_expiry_date", return_value="date"):
            self.assertEqual(consumers.session_expiry(store), "date")


class StreamTests(SocketTestCase):
    """Snapshots on subscribe, updates on changes."""

    async def test_limited_data_db(self):
        """Why the sensor data database is limited is sent to admins only."""
        limited = {"state": "connected", "connected": True, "configured": True, "reason": "No SELECT.", "limited": True}
        with mock.patch("service.datapool.get_status", return_value=limited):
            communicator = await self.login_and_connect()
            await self.subscribe(communicator, "datadb")
            self.assertEqual((await self.receive(communicator))["data"], limited | {"reason": None, "message": None})
            await sync_to_async(get_user_model().objects.filter(pk=self.user.pk).update)(is_superuser=True)
            await self.subscribe(communicator, "datadb", kind="unsubscribe")
            await self.subscribe(communicator, "datadb")
            self.assertEqual((await self.receive(communicator))["data"], limited)
        await communicator.disconnect()

    async def test_snapshots(self):
        """Every stream sends its current state at once, the document of the JSON API."""
        communicator = await self.login_and_connect()
        self.ensure_listener_started.assert_called_once()
        get_hub().publish(make_point("lab/a", timestamp=1.0, value=math.nan))
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        self.registry.handle(f"nodes/{NODE}/info", info())
        self.registry.handle(f"nodes/{NODE}/logs/error", logs(log_entry()))
        await self.subscribe(
            communicator, "status", "datadb", "configdb", "devices", "channels", f"logs:{NODE.upper()}"
        )
        received = {}
        for _ in range(6):
            message = await self.receive(communicator)
            self.assertEqual(message["type"], "update")
            received[message["stream"]] = message["data"]
        # The user is no admin: without the names of the servers and the texts of the errors
        self.assertEqual(received["status"], snapshots.for_user("status", snapshots.status(), admin=False))
        self.assertEqual(received["status"]["channels"], 1)
        self.ensure_monitor_started.assert_called_once()
        self.assertEqual(received["datadb"], snapshots.for_user("datadb", snapshots.data_db(), admin=False))
        self.assertEqual(received["datadb"]["state"], "connecting")
        self.get_repository.assert_called_once_with()  # The client reports the status of the configuration database
        self.assertEqual(received["configdb"], snapshots.for_user("configdb", snapshots.config_db(), admin=False))
        self.assertEqual(received["devices"], self.registry.as_dict())
        self.assertEqual(received["devices"]["nodes"][0]["label"], "Lab 1")
        self.assertEqual(received["channels"], snapshots.channels())
        self.assertIsNone(received["channels"][0]["value"])  # NaN is not valid JSON
        self.assertEqual(received[f"logs:{NODE}"], {"node_id": NODE} | NO_LOGS | {"error": [log_entry()]})
        # Subscribing again sends the state again
        await self.subscribe(communicator, "devices")
        self.assertEqual((await self.receive(communicator))["stream"], "devices")
        self.assertTrue(await communicator.receive_nothing(0.2))

    async def test_invalid_config_database(self):
        """A client of the configuration database that cannot be created does not stop the connection."""
        self.get_repository.side_effect = DatabaseUnavailable("Bad host")
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "configdb")
        self.assertEqual((await self.receive(communicator))["stream"], "configdb")

    async def test_updates(self):
        """A change is pushed; a change that does not change the document is not."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "devices", "status", f"logs:{NODE}")
        for _ in range(3):
            await self.receive(communicator)
        self.registry.handle(f"nodes/{NODE}/online", b"true")
        message = await self.receive(communicator)
        self.assertEqual(message["stream"], "devices")
        self.assertEqual(message["data"]["nodes"][0]["online"], True)
        # Not a change of the document: a device of a node whose info is unknown is not present
        self.registry.handle(f"nodes/{NODE}/hosts/{NODE}/devices/{NODE}/info", json.dumps({"node_started": 1}).encode())
        self.assertTrue(await communicator.receive_nothing(0.2))
        # A burst of changes is one update
        self.registry.handle(f"nodes/{NODE}/logs/error", logs(log_entry()))
        self.registry.handle(f"nodes/{NODE}/logs/warning", logs(log_entry()))
        message = await self.receive(communicator)
        self.assertEqual(message["data"]["warning"], [log_entry()])
        self.assertTrue(await communicator.receive_nothing(0.2))
        # A new listener: its logs are read again, but sent only if they changed
        events.notify(events.ALL_LOGS)
        self.assertTrue(await communicator.receive_nothing(0.2))
        self.registry.clear()
        received = {(await self.receive(communicator))["stream"] for _ in range(2)}
        self.assertEqual(received, {"devices", f"logs:{NODE}"})
        events.notify(events.STATUS)  # Unchanged
        events.notify("logs:other")  # Not subscribed
        self.assertTrue(await communicator.receive_nothing(0.2))

    async def test_channels_throttled(self):
        """The channels change with every data point: at most one update per interval, none without new points."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "channels")
        self.assertEqual((await self.receive(communicator))["data"], [])
        loop = asyncio.get_running_loop()
        start = loop.time()
        for index in range(20):
            get_hub().publish(make_point("lab/a", timestamp=float(index), value=index))
        message = await self.receive(communicator)
        self.assertGreaterEqual(loop.time() - start, 0.15)  # Not before the interval since the snapshot
        self.assertEqual(message["data"][0]["value"], 19)
        self.assertEqual(message["data"][0]["message_count"], 20)
        self.assertTrue(await communicator.receive_nothing(0.4))
        get_hub().publish(make_point("lab/a", timestamp=20.0, value=20))
        self.assertEqual((await self.receive(communicator, timeout=0.1))["data"][0]["value"], 20)  # At once

    async def test_unsubscribe(self):
        """No updates after unsubscribing; the logs follow the selected node."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "channels", f"logs:{NODE}")
        await self.receive(communicator)
        await self.receive(communicator)
        get_hub().publish(make_point("lab/a"))
        await self.subscribe(communicator, "channels", f"logs:{NODE}", "status", kind="unsubscribe")
        self.registry.handle(f"nodes/{NODE}/logs/error", logs(log_entry()))
        self.assertTrue(await communicator.receive_nothing(0.4))

    async def test_invalid_requests(self):
        """Invalid requests are answered with an error; the connection stays open."""
        communicator = await self.login_and_connect()
        for request in ("no json", "[]", '{"type": "subscribe"}', '{"type": "x", "streams": []}', "[" * 200_000):
            await communicator.send_to(text_data=request)
            message = await self.receive(communicator)
            self.assertEqual(message["type"], "error")
            self.assertNotIn("stream", message)
        await communicator.send_to(bytes_data=b"{}")
        self.assertEqual((await self.receive(communicator))["type"], "error")
        await communicator.send_json_to({"type": "subscribe", "streams": {"status": 1}})
        self.assertEqual((await self.receive(communicator))["type"], "error")
        await self.subscribe(communicator, "nope", "logs:nope", 5, "status")
        self.assertEqual(
            await self.receive(communicator), {"type": "error", "message": "Unknown stream 'nope'.", "stream": "nope"}
        )
        self.assertEqual((await self.receive(communicator))["stream"], "logs:nope")
        self.assertEqual(await self.receive(communicator), {"type": "error", "message": "Unknown stream 5."})
        self.assertEqual((await self.receive(communicator))["stream"], "status")

    async def test_stream_limit(self):
        """A connection can subscribe to a limited number of streams."""
        communicator = await self.login_and_connect()
        with mock.patch.object(consumers, "MAX_STREAMS", 2):
            await self.subscribe(communicator, "status", "devices", "channels", "status")
            self.assertEqual((await self.receive(communicator))["stream"], "status")
            self.assertEqual((await self.receive(communicator))["stream"], "devices")
            message = await self.receive(communicator)
            self.assertEqual((message["type"], message["stream"]), ("error", "channels"))
            self.assertEqual((await self.receive(communicator))["stream"], "status")

    async def test_request_limit(self):
        """A request that names too many streams is refused as a whole: none of them is answered."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, *["status"] * (consumers.MAX_REQUEST_STREAMS + 1))
        self.assertEqual((await self.receive(communicator))["type"], "error")
        await self.subscribe(communicator, "devices")
        self.assertEqual((await self.receive(communicator))["stream"], "devices")

    async def test_admin_streams(self):
        """Only admins get the last change of the service settings, at once and whenever the settings are saved."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "settings")
        self.assertEqual(
            await self.receive(communicator),
            {"type": "error", "message": "Only admins may subscribe to 'settings'.", "stream": "settings"},
        )
        await communicator.disconnect()
        await sync_to_async(get_user_model().objects.filter(pk=self.user.pk).update)(is_superuser=True)
        admin = await self.login_and_connect()
        change: dict[str, str | None] = {"updated_at": None, "updated_by": None}
        with mock.patch.object(snapshots.effective, "last_change", side_effect=lambda: dict(change)):
            await self.subscribe(admin, "settings")
            self.assertEqual(await self.receive(admin), {"type": "update", "stream": "settings", "data": change})
            change.update(updated_at="2026-12-07T09:30:00+00:00", updated_by="bob")
            events.notify(events.SETTINGS)
            self.assertEqual((await self.receive(admin))["data"], change)

    async def test_password_change_required(self):
        """
        A user who must change the password an admin set gets only the profile stream, not even the states of the site
        header; a connection opened once the password is changed gets all.
        """
        await sync_to_async(password_change.set_must_change_password)(self.user, True)
        communicator = await self.login_and_connect()
        refused = ("devices", "config-changes", "users", "status", "configdb", "datadb")
        await self.subscribe(communicator, *refused)
        for stream in refused:
            self.assertEqual(
                await self.receive(communicator),
                {"type": "error", "message": "You must change your password first.", "stream": stream},
            )
        await self.subscribe(communicator, "profile")
        message = await self.receive(communicator)
        self.assertEqual((message["type"], message["stream"]), ("update", "profile"))
        await communicator.disconnect()
        await sync_to_async(password_change.set_must_change_password)(self.user, False)
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "devices")
        message = await self.receive(communicator)
        self.assertEqual((message["type"], message["stream"]), ("update", "devices"))

    async def test_profile(self):
        """The profile of the user of the connection, at once and whenever the user is saved, but not of other users."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "profile")
        self.assertEqual(
            await self.receive(communicator),
            {
                "type": "update",
                "stream": "profile",
                "data": {
                    "username": "alice",
                    "first_name": "",
                    "last_name": "",
                    "email": "",
                    "email_verified": True,
                    "role": "viewer",
                },
            },
        )
        other = await sync_to_async(get_user_model().objects.create_user)("bob", password="secret")

        @sync_to_async
        def save_other():
            with self.captureOnCommitCallbacks(execute=True):
                other.save()

        await save_other()
        self.assertTrue(await communicator.receive_nothing(0.2))
        self.user.first_name = "Alice"
        await self.save_user()
        self.assertEqual(
            (await self.receive(communicator))["data"],
            {
                "username": "alice",
                "first_name": "Alice",
                "last_name": "",
                "email": "",
                "email_verified": True,
                "role": "viewer",
            },
        )
        self.assertEqual(await sync_to_async(snapshots.profile)(uuid.uuid4()), {})  # No such user
        # A new role is sent, too: the header shows it
        self.user.is_staff = True
        await self.save_user()
        self.assertEqual((await self.receive(communicator))["data"]["role"], "editor")
        # And a new username: an admin renamed the user, who stays connected
        self.user.username = "alicia"
        await self.save_user()
        self.assertEqual((await self.receive(communicator))["data"]["username"], "alicia")

        @sync_to_async
        def unconfirm():
            with self.captureOnCommitCallbacks(execute=True):
                verification.set_verified(self.user, False)

        # The flag is stored apart from the user: its changes are sent, too
        await unconfirm()
        self.assertFalse((await self.receive(communicator))["data"]["email_verified"])

    async def test_users(self):
        """Only admins get the user accounts, at once and whenever a user is saved, created or deleted."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "users")
        self.assertEqual(
            await self.receive(communicator),
            {"type": "error", "message": "Only admins may subscribe to 'users'.", "stream": "users"},
        )
        await communicator.disconnect()
        self.user.is_superuser = True
        await self.save_user()
        admin = await self.login_and_connect()
        await self.subscribe(admin, "users")
        data = (await self.receive(admin))["data"]
        self.assertEqual([(user["username"], user["role"]) for user in data["users"]], [("alice", "admin")])
        self.assertEqual((data["updated_at"], data["updated_by"]), (None, None))

        @sync_to_async
        def commit(change):
            with self.captureOnCommitCallbacks(execute=True):
                return change()

        def create_bob():
            bob = get_user_model().objects.create_user("bob", password="secret", email="bob@lab")
            record_change(self.user)  # Like the users API, in the transaction of the change
            return bob

        bob = await commit(create_bob)
        data = (await self.receive(admin))["data"]
        users = [(user["username"], user["email"]) for user in data["users"]]
        self.assertEqual(users, [("alice", ""), ("bob", "bob@lab")])
        self.assertEqual(data["updated_by"], "alice")
        await commit(bob.delete)
        self.assertEqual([user["username"] for user in (await self.receive(admin))["data"]["users"]], ["alice"])

    async def test_demoted_admin(self):
        """An admin who is demoted while connected gets no further update of the streams of the admins."""
        self.user.is_superuser = True
        await self.save_user()
        admin = await self.login_and_connect()
        await self.subscribe(admin, "users", "settings", "status")
        for stream in ("users", "settings", "status"):
            self.assertEqual((await self.receive(admin))["stream"], stream)
        await sync_to_async(get_user_model().objects.create_user)("bob", password="secret", email="bob@lab")
        # The session stays valid, so the connection stays open: saving the user pushes the users to the admins
        self.user.is_superuser = False
        await self.save_user()
        refused = {"type": "error", "message": "Only admins may subscribe to 'users'.", "stream": "users"}
        self.assertEqual(await self.receive(admin), refused)
        events.notify(events.USERS)
        events.notify(events.SETTINGS)
        refused = {"type": "error", "message": "Only admins may subscribe to 'settings'.", "stream": "settings"}
        self.assertEqual(await self.receive(admin), refused)
        self.assertTrue(await admin.receive_nothing(0.2))
        # Not subscribed anymore, and the other streams go on
        events.notify(events.USERS)
        events.notify(events.SETTINGS)
        events.notify(events.STATUS)
        self.assertEqual((await self.receive(admin))["stream"], "status")  # As the user may see it now
        self.assertTrue(await admin.receive_nothing(0.2))
        await self.subscribe(admin, "users", "status")
        message = await self.receive(admin)
        self.assertEqual((message["type"], message["stream"]), ("error", "users"))
        self.assertEqual((await self.receive(admin))["stream"], "status")

    async def test_details_for_admins_only(self):
        """
        Only admins get the names of the servers and the texts of the errors of the services; the other users get the
        state and a text for an error. The role is read for every update.
        """
        mqtt = {"state": "disconnected", "broker": "broker.example.com:1883", "brokers": ["b:1"], "last_error": "no"}
        mongo = {"state": "disconnected", "connected": False, "reason": "db.example.com:27017: refused"}
        postgres = {"state": "read-only", "connected": False, "configured": True, "reason": "pg.example.com: standby"}
        communicator = await self.login_and_connect()
        with (
            mock.patch.object(snapshots, "get_listener_status", return_value=mqtt),
            mock.patch.object(snapshots.config_status, "get_status", return_value=mongo),
            mock.patch.object(snapshots.datapool, "get_status", return_value=postgres),
        ):
            await self.subscribe(communicator, "status", "configdb", "datadb")
            for state, failed in (("disconnected", True), ("disconnected", True), ("read-only", False)):
                data = (await self.receive(communicator))["data"]
                self.assertEqual(data["state"], state)
                self.assertEqual(bool(data["message"]), failed)  # A read-only database is available
                self.assertNotRegex(str(data), "example.com|b:1|refused")
            counts = {"channels": 0, "subscribers": 0}
            self.user.is_superuser = True
            await self.save_user()
            for stream, data in (("status", mqtt | counts), ("configdb", mongo), ("datadb", postgres)):
                events.notify(stream)
                self.assertEqual(await self.receive(communicator), {"type": "update", "stream": stream, "data": data})

    async def test_promoted_admin(self):
        """A user who becomes an admin while connected can subscribe to the streams of the admins."""
        communicator = await self.login_and_connect()
        self.user.is_superuser = True
        await self.save_user()
        await self.subscribe(communicator, "users")
        message = await self.receive(communicator)
        self.assertEqual((message["type"], message["stream"]), ("update", "users"))

    async def test_disconnect(self):
        """Closing the connection stops its updates and pending timers."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "channels")
        await self.receive(communicator)
        get_hub().publish(make_point("lab/a"))
        await communicator.disconnect()
        self.communicators.remove(communicator)
        self.assertEqual(consumers._connections, set())  # pylint: disable=protected-access
        get_hub().publish(make_point("lab/a"))


class EventStreamTests(SocketTestCase):
    """The changes of the configuration database and the live data, sent as events."""

    def setUp(self):
        super().setUp()
        reset_change_hub()
        self.addCleanup(reset_change_hub)
        patcher = mock.patch.object(consumers, "ensure_watcher_started")
        self.ensure_watcher_started = patcher.start()
        self.addCleanup(patcher.stop)
        timing = mock.patch.multiple(consumers, BATCH_INTERVAL=0.01, STATUS_TIMEOUT=0.01)
        timing.start()
        self.addCleanup(timing.stop)

    async def subscribe_data(self, communicator, topics=None):
        """Subscribe to the live data, of all topics or of the topic filters, and wait until it is subscribed."""
        request = {"type": "subscribe", "streams": ["data"]}
        if topics is not None:
            request["topics"] = topics
        await communicator.send_json_to(request)
        await self.wait_for_subscribers(get_hub(), lambda count: count == 1)

    async def wait_for_subscribers(self, hub, condition):
        """Wait until the number of subscribers of the hub satisfies the condition."""
        for _ in range(100):
            if condition(hub.subscriber_count):
                return
            await asyncio.sleep(0.01)
        self.fail(f"{hub.subscriber_count} subscribers")

    async def test_config_changes(self):
        """The current status first, then changes, resets and status changes; an unchanged status is not repeated."""
        hub = get_change_hub()
        hub.publish(status_event(True))
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "config-changes")
        self.assertEqual(
            await self.receive(communicator),
            {"type": "event", "stream": "config-changes", "event": "status", "data": {"live": True}},
        )
        self.ensure_watcher_started.assert_called_once_with()
        hub.publish(status_event(True))
        hub.publish(change_event("delete", "hosts", "a", None, "alice", writer=str(self.user.pk)))
        hub.publish(reset_event())
        hub.publish(status_event(False, "down"))
        message = await self.receive(communicator)
        self.assertEqual(message["event"], "change")
        self.assertEqual((message["data"]["op"], message["data"]["user"]), ("delete", "alice"))
        self.assertNotIn(str(self.user.pk), json.dumps(message), "the id of the writer is not sent")
        self.assertEqual((await self.receive(communicator))["event"], "reset")
        self.assertEqual((await self.receive(communicator))["data"], {"live": False, "reason": "down"})
        await self.subscribe(communicator, "config-changes", kind="unsubscribe")
        await self.wait_for_subscribers(hub, lambda count: count == 0)
        hub.publish(reset_event())
        self.assertTrue(await communicator.receive_nothing(0.1))

    async def test_config_changes_before_the_first_status(self):
        """Without a status of the watcher, the stream reports that it connects; a status that follows soon is sent."""
        communicator = await self.login_and_connect()
        await self.subscribe(communicator, "config-changes")
        self.assertEqual(
            (await self.receive(communicator))["data"],
            {"live": False, "reason": "Connecting to the configuration database."},
        )
        reset_change_hub()
        hub = get_change_hub()
        asyncio.get_running_loop().call_later(0.05, hub.publish, status_event(True))
        with mock.patch.object(consumers, "STATUS_TIMEOUT", 1):
            await self.subscribe(communicator, "config-changes")  # Subscribing again starts over
            self.assertEqual((await self.receive(communicator))["data"], {"live": True})

    async def test_data(self):
        """Points arriving during the batch interval are sent as one event, other topics are filtered out."""
        communicator = await self.login_and_connect()
        await self.subscribe_data(communicator, ["lab/+"])
        self.ensure_listener_started.assert_called()
        hub = get_hub()
        before = time.time()
        hub.publish(make_point("lab/a", timestamp=1.0, value=math.inf))
        hub.publish(make_point("other/a", timestamp=1.0))
        hub.publish(make_point("lab/b", timestamp=2.0))
        message = await self.receive(communicator)
        self.assertEqual((message["type"], message["stream"], message["event"]), ("event", "data", "data"))
        # The server time, not a timestamp of the points: the time window of the live plots follows it
        self.assertTrue(before <= message["time"] <= time.time())
        self.assertEqual([point["topic"] for point in message["data"]], ["lab/a", "lab/b"])
        self.assertEqual(
            message["data"][0],
            {
                "topic": "lab/a",
                "timestamp": 1.0,
                "value": None,  # Infinity is not valid JSON
                "unit": "°C",
                "uuid": "00000000-0000-0000-0000-000000000001",
                "sid": 0,
            },
        )
        # Subscribing again replaces the topics
        await communicator.send_json_to({"type": "subscribe", "streams": ["data"], "topics": ["other/#"]})
        await asyncio.sleep(0.05)
        self.assertEqual(hub.subscriber_count, 1)
        hub.publish(make_point("lab/a", timestamp=3.0))
        hub.publish(make_point("other/a", timestamp=3.0))
        self.assertEqual([point["topic"] for point in (await self.receive(communicator))["data"]], ["other/a"])
        await self.subscribe(communicator, "data", kind="unsubscribe")
        await self.wait_for_subscribers(hub, lambda count: count == 0)

    async def test_data_overflow(self):
        """If the page cannot keep up, the oldest points are dropped and the page is told."""
        hub_module._hub = LiveDataHub(history_size=10, queue_size=2)  # pylint: disable=protected-access
        communicator = await self.login_and_connect()
        await self.subscribe_data(communicator)
        with mock.patch.object(consumers, "BATCH_INTERVAL", 0.1):
            for timestamp in (1.0, 2.0, 3.0):
                get_hub().publish(make_point(timestamp=timestamp))
            self.assertEqual(
                await self.receive(communicator),
                {"type": "event", "stream": "data", "event": "overflow", "data": {"dropped": 1}},
            )
            message = await self.receive(communicator)
        self.assertEqual([point["timestamp"] for point in message["data"]], [2.0, 3.0])

    async def test_invalid_topics(self):
        """Invalid topic filters are answered with an error for the stream; nothing is subscribed."""
        communicator = await self.login_and_connect()
        too_many = [f"t{index}" for index in range(MAX_TOPIC_FILTERS + 1)]
        for topics in (["a/#/b"], "lab/a", [1], too_many):
            await communicator.send_json_to({"type": "subscribe", "streams": ["data"], "topics": topics})
            message = await self.receive(communicator)
            self.assertEqual((message["type"], message["stream"]), ("error", "data"))
            self.assertTrue(message["message"].startswith("Invalid topic filter: "))
        self.assertEqual(get_hub().subscriber_count, 0)

    async def test_stream_limit(self):
        """The event streams count against the limit of streams."""
        communicator = await self.login_and_connect()
        with mock.patch.object(consumers, "MAX_STREAMS", 1):
            await self.subscribe(communicator, "config-changes", "status")
            received = {(await self.receive(communicator))["type"] for _ in range(2)}
        self.assertEqual(received, {"event", "error"})

    async def test_disconnect(self):
        """Closing the connection ends its event streams."""
        communicator = await self.login_and_connect()
        await self.subscribe_data(communicator)
        await self.subscribe(communicator, "config-changes")
        await self.receive(communicator)
        await communicator.disconnect()
        self.communicators.remove(communicator)
        await self.wait_for_subscribers(get_hub(), lambda count: count == 0)
        self.assertEqual(get_change_hub().subscriber_count, 0)

    async def test_hub_closed(self):
        """An event stream ends with its hub, e.g. when the hub of a test is reset."""
        communicator = await self.login_and_connect()
        await self.subscribe_data(communicator)
        await self.subscribe(communicator, "config-changes")
        await self.receive(communicator)
        get_hub().close()
        get_change_hub().close()
        self.assertTrue(await communicator.receive_nothing(0.1))


class ConsumerUnitTests(SimpleTestCase):
    """Edge cases of the consumer that a real connection hardly reaches."""

    async def test_send_after_close(self):
        """An update for a closed connection is dropped; a failing send is logged at debug level."""
        consumer = consumers.LiveConsumer()
        consumer.send = mock.AsyncMock(side_effect=OSError("closed"))
        consumer._streams["status"] = consumers._Stream(1.0)  # pylint: disable=protected-access
        with (
            self.assertLogs("realtime.consumers", level="DEBUG"),
            mock.patch.object(consumers, "snapshot", return_value={}),
            mock.patch.object(consumers, "is_admin", mock.AsyncMock(return_value=True)),
        ):
            await consumer.push("status")
        consumer._closed = True  # pylint: disable=protected-access
        await consumer.push("status", force=True)
        await consumer.push("devices")  # Not subscribed
        self.assertEqual(consumer.send.await_count, 1)
        await consumer.check_session()  # Closed: nothing to check
        await consumer.close_unauthorized()  # Closed already

    async def test_unsubscribed_while_reading(self):
        """An update of a stream read from the database is dropped if the stream is unsubscribed meanwhile."""
        consumer = consumers.LiveConsumer()
        consumer.send = mock.AsyncMock()
        consumer._streams["profile"] = consumers._Stream(1.0)  # pylint: disable=protected-access

        async def read(name):
            consumer.unsubscribe(name)
            return {}

        with mock.patch.object(consumer, "data", side_effect=read):
            await consumer.push("profile", force=True)
        consumer.send.assert_not_awaited()

    async def test_send_event_after_close(self):
        """An event for a closed connection is logged at debug level."""
        consumer = consumers.LiveConsumer()
        consumer.send = mock.AsyncMock(side_effect=OSError("closed"))
        with self.assertLogs("realtime.consumers", level="DEBUG") as captured:
            await consumer.send_event("data", "data", [])
        self.assertIn("Could not send the event of data", captured.output[0])

    async def test_disconnect_cancels_tasks(self):
        """Updates still being sent when the connection closes are cancelled."""
        consumer = consumers.LiveConsumer()
        consumer._spawn(asyncio.Event().wait())  # pylint: disable=protected-access
        task = next(iter(consumer._tasks))  # pylint: disable=protected-access
        await consumer.disconnect(1000)
        await asyncio.sleep(0)
        self.assertTrue(task.cancelled())

    def test_call_threadsafe_without_loop(self):
        """A consumer that never connected has no loop: nothing is called."""
        consumer = consumers.LiveConsumer()
        function = mock.Mock()
        consumer.call_threadsafe(function)
        function.assert_not_called()

    def test_parse_stream(self):
        """Stream names: the fixed streams and the logs of a node (normalized)."""
        self.assertEqual(consumers.parse_stream("status"), "status")
        self.assertEqual(consumers.parse_stream("profile"), "profile")
        self.assertEqual(consumers.parse_stream("users"), "users")
        self.assertEqual(consumers.parse_stream("config-changes"), "config-changes")
        self.assertEqual(consumers.parse_stream("data"), "data")
        self.assertEqual(consumers.parse_stream(f"logs:{NODE.upper()}"), f"logs:{NODE}")
        for name in ("logs", "logs:", "logs:1", None, ["status"]):
            with self.assertRaises(ValueError):
                consumers.parse_stream(name)
