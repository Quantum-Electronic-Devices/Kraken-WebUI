"""Tests of serving the web interface from a sub-path (KRAKEN_URL_PREFIX, see core.urlprefix)."""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from typing import Any

from asgiref.testing import ApplicationCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signals
from django.core.asgi import get_asgi_application
from django.db import close_old_connections
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import get_script_prefix, set_script_prefix

from config.asgi import application
from core.api import csrf_failure
from core.urlprefix import UrlPrefixMiddleware, cookie_prefix, url_prefix

PREFIX = "/kraken"


@contextmanager
def served_below(prefix: str = PREFIX):
    """
    The settings of ``KRAKEN_URL_PREFIX=prefix``. Like ``django.setup()`` at startup, the script prefix is set before
    ``STATIC_URL`` is read, so that it starts with the sub-path (Django adds the prefix once, when it reads the
    setting); ``STATIC_URL`` is given again, so that the static files storage takes the new value.
    """
    previous = get_script_prefix()
    with override_settings(FORCE_SCRIPT_NAME=prefix, STATIC_URL="static/"):
        set_script_prefix(prefix)
        try:
            yield
        finally:
            set_script_prefix(previous)


class UrlPrefixCastTests(SimpleTestCase):
    """The value of KRAKEN_URL_PREFIX is normalized."""

    def test_url_prefix(self):
        """One leading slash, no trailing slash; empty or a single slash means no sub-path."""
        for value, expected in (
            ("/kraken", "/kraken"),
            ("kraken/", "/kraken"),
            (" /lab/kraken/ ", "/lab/kraken"),
            ("/", ""),
            ("", ""),
        ):
            with self.subTest(value=value):
                self.assertEqual(url_prefix(value), expected)


class CookiePrefixTests(SimpleTestCase):
    """The start of the names of the cookies."""

    def test_cookie_prefix(self):
        """Another one for every sub-path and key, none of them that of a web interface at the root of the host."""
        prefixes = {cookie_prefix(*args) for args in (("/a", "key"), ("/b", "key"), ("/a", "other"), ("/a", ""))}
        self.assertEqual(len(prefixes | {cookie_prefix(None, "key")}), 5)
        self.assertEqual(cookie_prefix(None, "key"), cookie_prefix("", "other"))
        self.assertEqual(cookie_prefix("/a", "key"), cookie_prefix("/a", "key"))


class PrefixSettingsTests(SimpleTestCase):
    """The settings that depend on the sub-path when the server starts Django like uvicorn does (config.asgi)."""

    def setting(self, expression: str, prefix: str, **variables: str) -> str:
        """The value of ``expression`` in a new process that only imports config.asgi, with this KRAKEN_URL_PREFIX."""
        environment = os.environ | {
            "KRAKEN_URL_PREFIX": prefix,
            "DJANGO_SECRET_KEY": "test-key",
            "DJANGO_DEBUG": "false",
        }
        environment |= variables
        code = f"import config.asgi; from django.conf import settings; print({expression})"
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result.stdout.strip().splitlines()[-1]

    def test_static_url(self):
        """
        The static files are linked below the sub-path. get_asgi_application() sets no script prefix, and Django keeps
        the first value of a relative STATIC_URL, so the prefix must be part of the setting itself.
        """
        self.assertEqual(self.setting("settings.STATIC_URL", "/kraken"), "/kraken/static/")
        self.assertEqual(self.setting("settings.STATIC_URL", ""), "/static/")

    def test_cookies(self):
        """
        Below a sub-path, the cookies are only sent to the web interface. The path is encoded like in the requests of
        the browser. Cookies of the whole host with the same name would shadow them, so the names differ.
        """
        paths = "settings.SESSION_COOKIE_PATH, settings.CSRF_COOKIE_PATH"
        self.assertEqual(self.setting(paths, "/kraken"), "/kraken /kraken")
        self.assertEqual(self.setting(paths, "/labör"), "/lab%C3%B6r /lab%C3%B6r")
        self.assertEqual(self.setting(paths, ""), "/ /")

    def test_cookie_names(self):
        """The names stay the same while the earlier key is valid: the sessions must survive a change of the key."""
        names = "settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME"
        before = self.setting(names, "/kraken")
        prefix = cookie_prefix("/kraken", "test-key")
        self.assertEqual(before, f"{prefix}_sessionid {prefix}_csrftoken")
        changed = {"DJANGO_SECRET_KEY": "new-key"}
        self.assertEqual(self.setting(names, "/kraken", DJANGO_SECRET_KEY_FALLBACKS="test-key", **changed), before)
        self.assertNotEqual(self.setting(names, "/kraken", **changed), before)


class UrlPrefixMiddlewareTests(SimpleTestCase):
    """The scopes of HTTP requests and WebSocket connections start with the sub-path, however the proxy forwards."""

    async def scope_seen(self, scope: dict[str, Any]) -> dict[str, Any]:
        """The scope the application gets for ``scope``."""
        seen: list[dict[str, Any]] = []

        async def app(scope, receive, send):  # pylint: disable=unused-argument
            seen.append(scope)

        await UrlPrefixMiddleware(app)(scope, None, None)  # type: ignore[arg-type]
        return seen[0]

    async def test_paths(self):
        """The full path is kept, a stripped one gets the sub-path again, a root path of the server is taken off."""
        cases = (
            # The proxy forwards the full path (Traefik without StripPrefix)
            ({"path": "/kraken/live/", "raw_path": b"/kraken/live/"}, "/kraken/live/", b"/kraken/live/"),
            ({"path": "/kraken", "raw_path": b"/kraken"}, "/kraken", b"/kraken"),
            # The proxy strips the sub-path, or the request bypasses it (the health check of the Docker image)
            ({"path": "/live/", "raw_path": b"/live/"}, "/kraken/live/", b"/kraken/live/"),
            ({"path": "/krakenx/"}, "/kraken/krakenx/", None),
            # uvicorn --root-path /kraken adds the root path in front of the path it got
            (
                {"path": "/kraken/kraken/live/", "root_path": "/kraken", "raw_path": b"/kraken/kraken/live/"},
                "/kraken/live/",
                b"/kraken/live/",
            ),
            ({"path": "/kraken/live/", "root_path": "/kraken"}, "/kraken/live/", None),
        )
        with override_settings(FORCE_SCRIPT_NAME=PREFIX):
            for kind in ("http", "websocket"):
                for given, path, raw_path in cases:
                    with self.subTest(kind=kind, given=given):
                        seen = await self.scope_seen({"type": kind, **given})
                        self.assertEqual(seen["path"], path)
                        self.assertEqual(seen["root_path"], PREFIX)
                        self.assertEqual(seen.get("raw_path"), raw_path)

    async def test_unchanged(self):
        """Without a sub-path, and for the lifespan, the scope passes unchanged."""
        scope = {"type": "http", "path": "/live/"}
        self.assertIs(await self.scope_seen(scope), scope)
        with override_settings(FORCE_SCRIPT_NAME=PREFIX):
            scope = {"type": "lifespan"}
            self.assertIs(await self.scope_seen(scope), scope)


async def http_get(app, path: str, **scope: Any) -> tuple[int, dict[str, str], bytes]:
    """GET ``path`` from the ASGI application ``app``. Returns the status, the headers and the body."""
    # Like Django's AsyncClient: the database connection of the test must stay open
    signals.request_started.disconnect(close_old_connections)
    signals.request_finished.disconnect(close_old_connections)
    try:
        communicator = ApplicationCommunicator(
            app,
            {
                "type": "http",
                "method": "GET",
                "path": path,
                "query_string": b"",
                "headers": [(b"host", b"localhost")],
                **scope,
            },
        )
        await communicator.send_input({"type": "http.request", "body": b""})
        start = await communicator.receive_output(5)
        body = b""
        while True:
            message = await communicator.receive_output(5)
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
    finally:
        signals.request_started.connect(close_old_connections)
        signals.request_finished.connect(close_old_connections)
    headers = {key.decode().lower(): value.decode() for key, value in start["headers"]}
    return start["status"], headers, body


class ServedBelowSubPathTests(TestCase):
    """The pages, the API and the static files below the sub-path, through the ASGI application."""

    def setUp(self):
        # Django's handler sets the script prefix of the requests in the thread of the views: the other tests need "/"
        self.addCleanup(set_script_prefix, "/")

    async def test_pages(self):
        """The full and the stripped path give the same page, whose links all start with the sub-path."""
        with served_below():
            for path in ("/kraken/accounts/login/", "/accounts/login/"):
                with self.subTest(path=path):
                    status, _, body = await http_get(application, path)
                    self.assertEqual(status, 200)
                    page = body.decode()
                    self.assertIn('href="/kraken/static/css/kraken.css"', page)
                    self.assertIn('<script type="module" src="/kraken/static/js/pages/login.js"></script>', page)
                    self.assertIn('<body data-login-url="/kraken/accounts/login/">', page)
                    self.assertIn('action="/kraken/accounts/login/"', page)
                    self.assertNotIn('="/static/', page)
            status, headers, _ = await http_get(application, "/kraken/live/")
            self.assertEqual((status, headers["location"]), (302, "/kraken/accounts/login/?next=/kraken/live/"))
            # Not signed in: an unknown page and endpoint are answered like existing ones, also below the sub-path
            status, headers, _ = await http_get(application, "/kraken/nothing/")
            self.assertEqual((status, headers["location"]), (302, "/kraken/accounts/login/?next=/kraken/nothing/"))
            status, _, body = await http_get(application, "/kraken/api/nothing/")
            self.assertEqual((status, json.loads(body)), (401, {"error": "Authentication required."}))
            # The limit of the request body (core.bodylimit) also holds below the sub-path
            too_large = str(settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1).encode()
            request_headers = [(b"host", b"localhost"), (b"content-length", too_large)]
            status, _, _ = await http_get(
                application, "/kraken/accounts/login/", method="POST", headers=request_headers
            )
            self.assertEqual(status, 413)

    async def test_static_files(self):
        """The static files are found below the sub-path, whether the proxy strips it or not."""
        with served_below(), override_settings(SERVESTATIC_USE_FINDERS=True, SERVESTATIC_AUTOREFRESH=True):
            app = UrlPrefixMiddleware(get_asgi_application())
            for path in ("/kraken/static/css/kraken.css", "/static/css/kraken.css"):
                with self.subTest(path=path):
                    status, headers, _ = await http_get(app, path)
                    self.assertEqual(status, 200)
                    self.assertTrue(headers["content-type"].startswith("text/css"))


class SignedInBelowSubPathTests(TestCase):
    """
    The links of the pages for a signed-in user and the redirects start with the sub-path. The test client takes the
    sub-path as the script prefix, which the handlers of the servers set for every request.
    """

    def setUp(self):
        self.enterContext(served_below())
        self.user = get_user_model().objects.create_user("alice", password="secret")

    def test_sign_in(self):
        """After the login, the topology below the sub-path."""
        response = self.client.post("/accounts/login/", {"username": "alice", "password": "secret"})
        self.assertRedirects(response, "/kraken/", fetch_redirect_response=False)

    def test_page_urls(self):
        """The URLs of the WebSocket and of the configuration API, which have no name, start with the sub-path."""
        self.client.force_login(self.user)
        response = self.client.get("/")
        self.assertContains(response, 'data-socket-url="/kraken/ws/live/"')
        self.assertContains(response, f'data-csrf-cookie="{settings.CSRF_COOKIE_NAME}"')
        self.assertContains(response, 'data-document-url="/kraken/api/config/"')
        self.assertContains(response, 'data-graph-url="/kraken/api/topology/')

    def test_csrf_failure(self):
        """A stale form without a usable referer leads back to the topology below the sub-path."""
        request = RequestFactory().post("/accounts/login/")
        self.assertContains(csrf_failure(request), 'href="/kraken/"', status_code=403)
        response = csrf_failure(RequestFactory().post("/api/profile/"), "CSRF token missing.")
        self.assertEqual(response["Content-Type"], "application/json")
