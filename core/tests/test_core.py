"""Tests of the shared views, settings helpers and API helpers."""

import importlib
import json
import os
import re
import tempfile
from unittest import mock, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from config.env import env, is_set, optional_text, text, variable_source
from core.api import (
    admin_required,
    api_login_required,
    async_admin_required,
    csrf_failure,
    error_response,
    parse_json_body,
    staff_required_for_writes,
)

User = get_user_model()


class HealthCheckTests(SimpleTestCase):
    """The health check used by Docker."""

    def test_health_check(self):
        """The health check answers with status ok."""
        response = self.client.get(reverse("health_check"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


SAMPLE_DOTENV = settings.BASE_DIR / ".env.example"
# Listed in .env.example, but read by uvicorn (in the container environment), not by the settings.
UVICORN_VARIABLES = ("UVICORN_PORT", "UVICORN_HOST", "FORWARDED_ALLOW_IPS")


class EnvTests(SimpleTestCase):
    """Reading the configuration from the environment with django-environ."""

    def test_casts(self):
        """Booleans, numbers and lists are parsed by django-environ."""
        with mock.patch.dict(os.environ, {"FOO": "yes", "NUM": "7", "F": "1.5", "LIST": "a, b,c"}):
            self.assertTrue(env.bool("FOO", default=False))
            self.assertEqual(env.int("NUM", default=1), 7)
            self.assertEqual(env.float("F", default=0.0), 1.5)
            self.assertEqual(env.list("LIST", cast=str.strip, default=[]), ["a", "b", "c"])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(env.bool("FOO", default=True))
            self.assertEqual(env.list("LIST", cast=str.strip, default=[]), [])
            self.assertIsNone(env("SECRET", cast=text, default=None))

    def test_text_drops_trailing_line_breaks(self):
        """Secret files usually end with a line break, which is not part of the value."""
        self.assertEqual(text("secret\r\n"), "secret")
        self.assertEqual(text(" spaced "), " spaced ")
        self.assertIsNone(optional_text("\n"))
        self.assertEqual(optional_text("user\n"), "user")

    def test_secret_from_file(self):
        """A ``_FILE`` secret takes precedence, is not cached and loses its trailing line break."""
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as secret_file:
            secret_file.write("from-file\n")
        self.addCleanup(os.unlink, secret_file.name)
        with mock.patch.dict(os.environ, {"SECRET": "value", "SECRET_FILE": secret_file.name}, clear=True):
            self.assertEqual(env("SECRET", cast=text), "from-file")
            with open(secret_file.name, "w", encoding="utf-8") as changed:
                changed.write("changed")
            self.assertEqual(env("SECRET", cast=text), "changed")

    def test_escaped_dollar(self):
        """A leading ``$`` refers to another variable; ``\\$`` is a literal dollar sign."""
        with mock.patch.dict(os.environ, {"OTHER": "target", "REF": "$OTHER", "LITERAL": "\\$ecret"}, clear=True):
            self.assertEqual(env("REF", cast=text), "target")
            self.assertEqual(env("LITERAL", cast=text), "$ecret")

    def test_dotenv_file(self):
        """A .env file fills in missing variables, set variables win, and its values count as set."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            dotenv = os.path.join(tmp_dir, ".env")
            with open(dotenv, "w", encoding="utf-8") as file:
                file.write("# comment\nMQTT_HOST=broker.from-file\nLOG_LEVEL=DEBUG\n")
            with mock.patch.dict(os.environ, {"LOG_LEVEL": "ERROR"}, clear=True):
                env.read_env(dotenv)
                self.assertEqual(env("MQTT_HOST", cast=text), "broker.from-file")
                self.assertEqual(env.str("LOG_LEVEL"), "ERROR")
                self.assertTrue(is_set("MQTT_HOST"))
            with mock.patch.dict(os.environ, {}, clear=True):
                env.read_env(os.path.join(tmp_dir, "missing.env"))
                self.assertFalse(is_set("MQTT_HOST"))

    def test_source(self):
        """A variable set before .env was read comes from the environment, also as a _FILE secret; else from .env."""
        environment = "the environment, which wins over .env"
        self.assertEqual(variable_source("DJANGO_DEBUG", {"DJANGO_DEBUG"}), environment)
        self.assertEqual(variable_source("DJANGO_DEBUG", {"DJANGO_DEBUG_FILE"}), environment)
        self.assertEqual(variable_source("DJANGO_DEBUG", {"MQTT_HOST"}), ".env")

    @skipUnless(SAMPLE_DOTENV.exists(), ".env.example is not part of the Docker image")
    def test_sample_dotenv(self):
        """.env.example sets nothing as shipped and only lists variables the web interface reads."""
        sample = SAMPLE_DOTENV
        with mock.patch.dict(os.environ, {}, clear=True):
            env.read_env(sample)
            self.assertEqual(dict(os.environ), {})
        with open(sample, encoding="utf-8") as file:
            names = re.findall(r"^#([A-Z][A-Z0-9_]+)=", file.read(), flags=re.MULTILINE)
        with open(settings.BASE_DIR / "config" / "settings.py", encoding="utf-8") as file:
            source = file.read()
        self.assertGreater(len(names), 15)
        for name in names:
            if name not in UVICORN_VARIABLES:
                self.assertIn(f'"{name}"', source, name)
        with open(settings.BASE_DIR / "Dockerfile", encoding="utf-8") as file:
            dockerfile = file.read()
        for name in UVICORN_VARIABLES:
            self.assertIn(name, names)
            self.assertIn(name, dockerfile)

    def test_settings_read_dotenv_next_to_manage_py(self):
        """The settings load the .env file from the project root."""
        with open(settings.BASE_DIR / "config" / "settings.py", encoding="utf-8") as file:
            self.assertIn('env.read_env(BASE_DIR / ".env")', file.read())

    def test_is_set(self):
        """
        Variables count as set if they are non-empty or their ``_FILE`` variant names a readable file; files are not
        read. A secret file that cannot be read is ignored, as when reading the value.
        """
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET": ""}, clear=True):
            self.assertFalse(is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET": "x"}, clear=True):
            self.assertTrue(is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET_FILE": "/does/not/exist"}, clear=True):
            self.assertFalse(is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET_FILE": "/does/not/exist", "SECRET": "x"}, clear=True):
            self.assertTrue(is_set("SECRET"))
        with tempfile.NamedTemporaryFile("w", encoding="utf-8") as secret_file:
            with mock.patch.dict(os.environ, {"SECRET_FILE": secret_file.name}, clear=True):
                self.assertTrue(is_set("SECRET"))

    def test_unreadable_secret_file(self):
        """
        A ``_FILE`` secret that cannot be read (missing, a directory, not text) is ignored with one warning per file,
        instead of stopping the server: the variable without the suffix, or the default, is used.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            binary = os.path.join(tmp_dir, "binary")
            with open(binary, "wb") as file:
                file.write(b"\xff\xfe")
            for path in (os.path.join(tmp_dir, "missing"), tmp_dir, binary):
                with self.subTest(path=path), mock.patch.dict(os.environ, {"SECRET_FILE": path}, clear=True):
                    with self.assertLogs("config.env", "WARNING") as logs:
                        self.assertEqual(env("SECRET", cast=text, default="default"), "default")
                    self.assertEqual(len(logs.output), 1)
                    self.assertIn(f"Ignoring SECRET_FILE: cannot read {path} (", logs.output[0])
                    self.assertIn("Using SECRET instead, if set.", logs.output[0])
                    # The variable without the suffix is used; the same file is warned about once
                    with mock.patch.dict(os.environ, {"SECRET": "plain"}), self.assertNoLogs("config.env"):
                        self.assertEqual(env("SECRET", cast=text), "plain")
        # A file without permission to read it (the tests may run as root, who may read every file)
        with (
            mock.patch.dict(os.environ, {"SECRET_FILE": "/run/secrets/locked"}, clear=True),
            mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")),
            self.assertLogs("config.env", "WARNING") as logs,
        ):
            self.assertIsNone(env("SECRET", cast=optional_text, default=None))
        self.assertIn("Ignoring SECRET_FILE: cannot read /run/secrets/locked (Permission denied).", logs.output[0])
        with (
            mock.patch.dict(os.environ, {"SECRET_FILE": "/run/secrets/locked"}, clear=True),
            mock.patch("os.path.isfile", return_value=True),
            mock.patch("os.access", return_value=False),
        ):
            self.assertFalse(is_set("SECRET"))


class ApiHelperTests(TestCase):
    """The helpers shared by the JSON API views."""

    def setUp(self):
        self.factory = RequestFactory()

    def test_error_response(self):
        """Errors are wrapped in a JSON object, details are optional."""
        response = error_response("Boom", status=400)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(json.loads(response.content), {"error": "Boom"})
        response = error_response("Boom", status=422, details=[1])
        self.assertEqual(json.loads(response.content), {"error": "Boom", "details": [1]})

    def test_api_login_required(self):
        """Anonymous users get a 401, authenticated users reach the view."""
        view = api_login_required(lambda request: HttpResponse("ok"))
        request = self.factory.get("/")
        request.user = AnonymousUser()
        self.assertEqual(view(request).status_code, 401)
        request.user = User(username="alice")
        self.assertEqual(view(request).content, b"ok")

    def test_admin_required(self):
        """Anonymous users get a 401, staff users a 403, superusers reach the view."""
        view = admin_required(lambda request: HttpResponse("ok"))
        request = self.factory.get("/")
        for user, status in (
            (AnonymousUser(), 401),
            (User(username="alice"), 403),
            (User(username="bob", is_staff=True), 403),
            (User(username="carol", is_staff=True, is_superuser=True), 200),
        ):
            request.user = user
            self.assertEqual(view(request).status_code, status, user)

    async def test_async_admin_required(self):
        """The async variant behaves the same."""

        async def view(request):
            return HttpResponse("ok")

        wrapped = async_admin_required(view)
        for user, status in (
            (AnonymousUser(), 401),
            (User(username="bob", is_staff=True), 403),
            (User(username="carol", is_superuser=True), 200),
        ):
            request = self.factory.get("/")

            async def auser(user=user):
                return user

            request.auser = auser
            response = await wrapped(request)
            self.assertEqual(response.status_code, status, user)

    def test_staff_required_for_writes(self):
        """Reading is open to all users, writing only to staff."""
        user = User(username="bob", is_staff=False)
        request = self.factory.get("/")
        request.user = user
        self.assertIsNone(staff_required_for_writes(request))
        request = self.factory.post("/")
        request.user = user
        response = staff_required_for_writes(request)
        assert response is not None
        self.assertEqual(response.status_code, 403)
        user.is_staff = True
        self.assertIsNone(staff_required_for_writes(request))

    def test_csrf_failure(self):
        """API requests get a JSON error with the reason, pages Django's HTML page."""
        response = csrf_failure(self.factory.post("/api/service/settings/test/"), "CSRF token incorrect.")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            json.loads(response.content),
            {
                "error": (
                    "The request was rejected by the CSRF protection (CSRF token incorrect.) "
                    "Reload the page and try again."
                )
            },
        )

    def test_csrf_failure_page(self):
        """Pages get a page like the login page, that links to the page of the form, never to another site."""
        request = self.factory.post(
            "/accounts/password-reset/", HTTP_REFERER="http://testserver/accounts/password-reset/"
        )
        response = csrf_failure(request, "CSRF token from POST incorrect.")
        self.assertEqual((response.status_code, response["Content-Type"]), (403, "text/html; charset=utf-8"))
        page = response.content.decode()
        self.assertIn("<title>This page has expired", page)
        self.assertIn("it was opened before you signed in or out", page)
        self.assertIn('href="http://testserver/accounts/password-reset/">Open the page again</a>', page)
        for referer in ("https://evil.example/", ""):
            request = self.factory.post("/accounts/logout/", HTTP_REFERER=referer)
            self.assertIn('href="/">', csrf_failure(request, "CSRF token missing.").content.decode())

    def test_parse_json_body(self):
        """Only JSON objects are accepted."""
        request = self.factory.post("/", data=b'{"a": 1}', content_type="application/json")
        self.assertEqual(parse_json_body(request), {"a": 1})
        # Also a body nested too deeply for Python, and an integer with more digits than Python converts
        for body in (b"[1]", b"", b"{broken", b'{"a": ' + b"[" * 100_000, b'{"a": 1' + b"0" * 5000 + b"}"):
            request = self.factory.post("/", data=body, content_type="application/json")
            with self.assertRaises(ValueError):
                parse_json_body(request)


class AsgiTests(SimpleTestCase):
    """The ASGI entry point used by the production server."""

    databases = {"default"}  # The first import applies the stored settings

    def test_asgi_application(self):
        """The module exposes a callable ASGI application and applies the stored settings once the apps are ready."""
        from config import asgi  # pylint: disable=import-outside-toplevel

        with mock.patch("service.apply.apply_startup_settings") as apply_startup_settings:
            importlib.reload(asgi)
        self.assertTrue(callable(asgi.application))
        apply_startup_settings.assert_called_once_with()


class PageNotFoundTests(TestCase):
    """Unknown pages and API endpoints (``handler404``)."""

    def setUp(self):
        self.user = User.objects.create_user("viewer", password="pw-viewer-1")

    def test_unknown_page(self):
        """An unknown page gets a page like the others, that leads back to the topology."""
        self.client.force_login(self.user)
        with self.assertLogs("django.request", "WARNING") as logs:
            response = self.client.get("/no/such/page/")
        self.assertContains(response, "<title>Not found | Kraken</title>", status_code=404)
        self.assertContains(response, "Page not found", status_code=404)
        self.assertContains(response, f'href="{reverse("web:topology")}">Back to the topology', status_code=404)
        self.assertNotContains(response, "URLconf", status_code=404)  # Not the patterns tried
        self.assertEqual(logs.records[0].getMessage(), "Not Found: /no/such/page/ (user viewer, 127.0.0.1)")

    def test_unknown_page_when_not_signed_in(self):
        """
        A visitor learns nothing about which pages exist: an unknown page is answered like an existing one that needs a
        signed-in user, with a redirect to the login page.
        """
        for path in ("/no/such/page/", reverse("web:live")):
            with self.subTest(path=path):
                response = self.client.get(f"{path}?a=1")
                self.assertRedirects(response, f"{reverse('login')}?next={path}%3Fa%3D1", fetch_redirect_response=False)

    def test_message_of_the_view(self):
        """The message of an ``Http404`` raised by a view is not shown."""
        self.client.force_login(self.user)
        with self.assertLogs("django.request", "WARNING"):
            response = self.client.get(reverse("web:config-list", args=["nothing"]))
        self.assertContains(response, "Page not found", status_code=404)
        self.assertNotContains(response, "Unknown collection", status_code=404)

    def test_unknown_api_endpoint(self):
        """
        An unknown API endpoint gets a JSON error. A visitor gets the 401 of every endpoint, so the answer does not
        tell which endpoints exist.
        """
        for path in ("/api/no-such-endpoint/", reverse("service:users")):
            with self.subTest(path=path), self.assertLogs("django.request", "WARNING"):
                response = self.client.get(path)
            self.assertEqual((response.status_code, response.json()), (401, {"error": "Authentication required."}))
        self.client.force_login(self.user)
        with self.assertLogs("django.request", "WARNING"):
            response = self.client.get("/api/no-such-endpoint/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "Not found."})
