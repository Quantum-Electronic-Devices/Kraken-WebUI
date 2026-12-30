"""Tests of the limit for the size of request bodies (core.bodylimit), through the ASGI application."""

import asyncio
import json
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from config.asgi import application
from core.bodylimit import LOGIN_PATH, RESTORE_PATHS, TOO_LARGE_BODY, body_limit, limit_request_body, read_file
from realtime.tests.communicator import WebsocketCommunicator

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

    @override_settings(RESTORE_MAX_SIZE=3 * LIMIT)
    async def test_restore(self):
        """The requests that restore a backup may be as large as a backup file, also below a sub-path."""
        echo_body = limit_request_body(echo)
        for path in RESTORE_PATHS:
            with self.subTest(path=path):
                status, body, _ = await request(echo_body, http_scope(path), [b"x" * 600] * 5)
                self.assertEqual((status, len(body)), (200, 3000))
                too_large = http_scope(path, headers=[(b"content-length", b"3001")])
                status, _, _ = await request(echo_body, too_large, [b"x" * 3001])
                self.assertEqual(status, 413)
                with override_settings(FORCE_SCRIPT_NAME="/kraken"):
                    status, _, _ = await request(echo_body, http_scope(f"/kraken{path}"), [b"x" * 600] * 5)
                self.assertEqual(status, 200)
        other = http_scope("/api/service/backup/config/")
        status, _, _ = await request(limit_request_body(read_all), other, [b"x" * 600] * 5)
        self.assertEqual(status, 413)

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
