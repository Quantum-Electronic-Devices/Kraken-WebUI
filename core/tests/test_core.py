"""Tests of the shared views, settings helpers and API helpers."""

import importlib
import json
import os
import tempfile
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from config.env import env_bool, env_is_set, env_list, load_secret
from core.api import (
    admin_required,
    api_login_required,
    async_admin_required,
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


class EnvTests(SimpleTestCase):
    """Reading the configuration from the environment."""

    def test_env_bool(self):
        """Booleans accept common spellings and fall back to the default."""
        with mock.patch.dict(os.environ, {"FOO": " Yes "}):
            self.assertTrue(env_bool("FOO", False))
        with mock.patch.dict(os.environ, {"FOO": "off"}):
            self.assertFalse(env_bool("FOO", True))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(env_bool("FOO", True))

    def test_env_list(self):
        """Lists are split at commas and empty entries are dropped."""
        with mock.patch.dict(os.environ, {"FOO": "a, b,,c "}):
            self.assertEqual(env_list("FOO", ""), ["a", "b", "c"])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(env_list("FOO", ""), [])

    def test_load_secret_from_variable(self):
        """Secrets can be passed directly."""
        with mock.patch.dict(os.environ, {"SECRET": "value"}, clear=True):
            self.assertEqual(load_secret("SECRET"), "value")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(load_secret("SECRET"))
            self.assertEqual(load_secret("SECRET", "default"), "default")

    def test_load_secret_from_file(self):
        """A secret file takes precedence and its trailing newline is stripped."""
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as secret_file:
            secret_file.write("from-file\n")
        self.addCleanup(os.unlink, secret_file.name)
        with mock.patch.dict(os.environ, {"SECRET": "value", "SECRET_FILE": secret_file.name}, clear=True):
            self.assertEqual(load_secret("SECRET"), "from-file")

    def test_env_is_set(self):
        """A variable or its file counts as set, unless it is empty."""
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(env_is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET": "", "SECRET_FILE": ""}, clear=True):
            self.assertFalse(env_is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET": "x"}, clear=True):
            self.assertTrue(env_is_set("SECRET"))
        with mock.patch.dict(os.environ, {"SECRET_FILE": "/run/secrets/x"}, clear=True):
            self.assertTrue(env_is_set("SECRET"))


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

    def test_parse_json_body(self):
        """Only JSON objects are accepted."""
        request = self.factory.post("/", data=b'{"a": 1}', content_type="application/json")
        self.assertEqual(parse_json_body(request), {"a": 1})
        for body in (b"[1]", b"", b"{broken"):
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
