"""Tests of the limit for the size of request bodies (core.bodylimit), through the ASGI application."""

import asyncio
import json
from unittest import mock

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from config.asgi import application
from core.bodylimit import LOGIN_PATH, RESTORE_PATHS, TOO_LARGE_BODY, body_limit, limit_request_body, read_file
from realtime.tests.communicator import WebsocketCommunicator
from service.models import User

LIMIT = 1000


def http_scope(path, method="POST", headers=()):
    """The scope of an HTTP request to the test server."""
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), *headers],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }


async def request(app, scope, chunks):
    """Send the body in chunks to the application and return the status and the body of the response."""
    messages = [{"type": "http.request", "body": chunk, "more_body": True} for chunk in chunks]
    messages.append({"type": "http.request", "body": b"", "more_body": False})
    received = 0
    sent = []

    async def receive():
        nonlocal received
        if received < len(messages):
            received += 1
            return messages[received - 1]
        await asyncio.Event().wait()  # The client waits for the response, Django cancels this
        raise AssertionError("not reached")  # pragma: no cover

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(app(scope, receive, send), 5)
    start = next(message for message in sent if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
    return start["status"], body, received


@override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=LIMIT)
class BodyLimitTests(SimpleTestCase):
    """Bodies above DATA_UPLOAD_MAX_MEMORY_SIZE are refused with 413 before Django reads them."""

    async def test_content_length_too_large(self):
        """A larger Content-Length is refused at once, without reading the body or calling Django."""
        scope = http_scope("/accounts/login/", headers=[(b"content-length", str(LIMIT + 1).encode())])
        with mock.patch("django.core.handlers.asgi.ASGIHandler.read_body") as read_body:
            status, body, received = await request(application, scope, [b"x" * (LIMIT + 1)])
        self.assertEqual((status, body, received), (413, TOO_LARGE_BODY, 0))
        read_body.assert_not_called()

    async def test_chunked_body_too_large(self):
        """A body without Content-Length is refused as soon as it grows beyond the limit."""
        scope = http_scope("/accounts/login/", headers=[(b"content-type", b"multipart/form-data; boundary=b")])
        status, body, received = await request(application, scope, [b"x" * 600] * 5)
        self.assertEqual((status, body), (413, TOO_LARGE_BODY))
        self.assertEqual(received, 2)  # The rest of the body is not read

    async def test_wrong_content_length(self):
        """A Content-Length smaller than the body does not get it past the limit."""
        scope = http_scope("/accounts/login/", headers=[(b"content-length", b"10")])
        status, _, _ = await request(application, scope, [b"x" * 600] * 5)
        self.assertEqual(status, 413)

    async def test_invalid_content_length(self):
        """An invalid Content-Length (uvicorn refuses it already) is ignored and the bytes are counted."""
        scope = http_scope("/accounts/login/", headers=[(b"content-length", b"many")])
        status, _, _ = await request(application, scope, [b"x" * 600] * 5)
        self.assertEqual(status, 413)

    async def test_body_within_limit(self):
        """A body up to the limit reaches the view, in one piece or in chunks."""
        echo_body = limit_request_body(echo)
        for headers in ([(b"content-length", str(LIMIT).encode())], []):
            with self.subTest(headers=headers):
                status, body, _ = await request(echo_body, http_scope("/", headers=headers), [b"x" * 500] * 2)
                self.assertEqual((status, body), (200, b"x" * LIMIT))

    async def test_get_request(self):
        """A request without a body is answered by Django as before."""
        status, body, _ = await request(application, http_scope("/health/", method="GET"), [])
        self.assertEqual((status, json.loads(body)), (200, {"status": "ok"}))

    async def test_response_already_started(self):
        """An application that answers before reading the whole body keeps its response."""
        status, body, _ = await request(limit_request_body(answer_early), http_scope("/"), [b"x" * 600] * 5)
        self.assertEqual((status, body), (400, b"early"))

    async def test_reading_on(self):
        """An application that reads on after the body was refused gets no more of it."""
        status, _, received = await request(limit_request_body(read_all), http_scope("/"), [b"x" * 600] * 5)
        self.assertEqual((status, received), (413, 2))

    async def test_client_gone(self):
        """A client that disconnects is passed on to Django, which answers nothing."""
        sent = []

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)  # pragma: no cover

        await application(http_scope("/accounts/login/"), receive, send)
        self.assertEqual(sent, [])

    @override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=None)
    async def test_no_limit(self):
        """With DATA_UPLOAD_MAX_MEMORY_SIZE = None, bodies of any size pass, as in Django."""
        status, body, _ = await request(limit_request_body(echo), http_scope("/"), [b"x" * 600] * 5)
        self.assertEqual((status, len(body)), (200, 3000))

    def test_restore_paths(self):
        """The larger limit is that of the views that restore a backup, and never smaller than the general one."""
        self.assertEqual(RESTORE_PATHS, {reverse("service:restore-config"), reverse("service:restore-sensors")})
        with override_settings(RESTORE_MAX_SIZE=10):
            self.assertEqual(body_limit(reverse("service:restore-config")), LIMIT)
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=None):
            self.assertIsNone(body_limit(reverse("service:restore-config")))

    def test_login(self):
        """A sign-in attempt has a smaller limit, also below a sub-path."""
        self.assertEqual(LOGIN_PATH, reverse("login"))
        with override_settings(LOGIN_MAX_SIZE=10):
            self.assertEqual(body_limit(LOGIN_PATH), 10)
            with override_settings(FORCE_SCRIPT_NAME="/kraken"):
                self.assertEqual(body_limit(f"/kraken{LOGIN_PATH}"), 10)

    @override_settings(RESTORE_MAX_SIZE=3 * LIMIT)
    def test_read_file(self):
        """A view reads a backup file up to the larger limit, which request.body would refuse."""
        path = reverse("service:restore-config")
        post = RequestFactory().post
        self.assertEqual(read_file(post(path, b"x" * 3000, content_type="application/json")), b"x" * 3000)
        self.assertIsNone(read_file(post(path, b"x" * 3001, content_type="application/json")))
        self.assertIsNone(read_file(post("/api/config/hosts/", b"x" * 1001, content_type="application/json")))

    async def test_websocket(self):
        """WebSocket connections are not affected: messages larger than the limit still arrive."""
        received = []

        async def socket(scope, receive, send):  # pylint: disable=unused-argument
            await receive()
            await send({"type": "websocket.accept"})
            received.append(await receive())

        communicator = WebsocketCommunicator(limit_request_body(socket), "/ws/")
        self.assertTrue(await communicator.connect())
        await communicator.send_to(text_data="x" * (LIMIT + 1))
        await communicator.wait()
        self.assertEqual(received, [{"type": "websocket.receive", "text": "x" * (LIMIT + 1)}])


@override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=LIMIT, RESTORE_MAX_SIZE=3 * LIMIT)
class RestoreTests(TestCase):
    """Only the body of an admin is read by the requests that restore a backup, up to the size of a backup file."""

    # Created in setUpTestData()
    admin: User
    editor: User
    inactive: User

    @classmethod
    def setUpTestData(cls):
        create_user = get_user_model().objects.create_user
        cls.admin = create_user("alice", is_staff=True, is_superuser=True)
        cls.editor = create_user("bob", is_staff=True)
        cls.inactive = create_user("carol", is_staff=True, is_superuser=True, is_active=False)

    @staticmethod
    def sign_in(user):
        """Sign in a user and return the key of the session."""
        client = Client()
        client.force_login(user)
        return client.session.session_key

    @staticmethod
    def scope(path, session=None, headers=()):
        """The scope of a request with a session cookie."""
        cookie = [(b"cookie", f"other=1; {settings.SESSION_COOKIE_NAME}={session}".encode())] if session else []
        return http_scope(path, headers=[*cookie, *headers])

    async def size(self, path, session):
        """The size of the body the application gets from one of 3000 bytes."""
        status, body, _ = await request(limit_request_body(echo), self.scope(path, session), [b"x" * 600] * 5)
        self.assertEqual(status, 200)
        return len(body)

    async def test_admin(self):
        """An admin may send a file up to the larger limit, also below a sub-path."""
        session = await sync_to_async(self.sign_in)(self.admin)
        for path in RESTORE_PATHS:
            with self.subTest(path=path):
                self.assertEqual(await self.size(path, session), 3000)
                too_large = self.scope(path, session, [(b"content-length", b"3001")])
                status, _, _ = await request(limit_request_body(echo), too_large, [b"x" * 3001])
                self.assertEqual(status, 413)
                with override_settings(FORCE_SCRIPT_NAME="/kraken"):
                    self.assertEqual(await self.size(f"/kraken{path}", session), 3000)
        other = self.scope("/api/service/backup/config/", session)
        status, _, _ = await request(limit_request_body(read_all), other, [b"x" * 600] * 5)
        self.assertEqual(status, 413)

    async def test_others(self):
        """The application gets nothing of the body of anyone else."""
        editor, inactive = [await sync_to_async(self.sign_in)(user) for user in (self.editor, self.inactive)]
        for name, session in (("none", None), ("unknown", "x" * 32), ("editor", editor), ("inactive", inactive)):
            with self.subTest(session=name):
                self.assertEqual(await self.size(reverse("service:restore-config"), session), 0)

    async def test_answer_of_the_view(self):
        """Without an admin, Django stores nothing and the view answers as usual."""
        for user, expected in ((None, 401), (self.editor, 403)):
            with self.subTest(user=user):
                session = user and await sync_to_async(self.sign_in)(user)
                token = b"a" * 32
                headers = [(b"x-csrftoken", token), (b"cookie", settings.CSRF_COOKIE_NAME.encode() + b"=" + token)]
                scope = self.scope(reverse("service:restore-config"), session, headers)
                status, _, _ = await request(application, scope, [b"x" * 600] * 5)
                self.assertEqual(status, expected)

    async def test_dropped_body(self):
        """An application that waits until the client is gone gets none of its body."""
        messages = [{"type": "http.request", "body": b"x", "more_body": True}, {"type": "http.disconnect"}]
        received = []

        async def receive():
            return messages.pop(0)

        async def wait(scope, receive, send):  # pylint: disable=unused-argument
            received.extend([await receive(), await receive()])

        await limit_request_body(wait)(self.scope(reverse("service:restore-config")), receive, mock.AsyncMock())
        self.assertEqual(
            received, [{"type": "http.request", "body": b"", "more_body": False}, {"type": "http.disconnect"}]
        )

    async def test_changed_secret_key(self):
        """A session signed with an old secret key keeps its id: only the view may send the cookie of a new one."""
        session = await sync_to_async(self.sign_in)(self.admin)
        with override_settings(SECRET_KEY="new", SECRET_KEY_FALLBACKS=[settings.SECRET_KEY]):
            for _ in range(2):
                self.assertEqual(await self.size(reverse("service:restore-config"), session), 3000)


async def echo(scope, receive, send):  # pylint: disable=unused-argument
    """An application that answers with the body it received."""
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": body})


async def answer_early(scope, receive, send):  # pylint: disable=unused-argument
    """An application that answers 400 after the first chunk, and then reads on until the client is gone."""
    await receive()
    await send({"type": "http.response.start", "status": 400, "headers": []})
    await send({"type": "http.response.body", "body": b"early"})
    while (await receive())["type"] != "http.disconnect":
        pass


async def read_all(scope, receive, send):  # pylint: disable=unused-argument
    """An application that keeps reading after the client is gone, and then answers nothing."""
    for _ in range(3):
        await receive()
