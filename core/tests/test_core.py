"""Tests of the shared views, settings helpers and API helpers."""

import importlib
import json
from typing import Any
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from core.api import (
    admin_required,
    api_login_required,
    async_admin_required,
    async_json_body,
    csrf_failure,
    error_response,
    json_body,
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

    async def test_json_body(self):
        """The decorators pass the JSON object to the function and answer an invalid body themselves."""

        @json_body
        def sync_view(request, data, name):
            return JsonResponse({name: data})

        @async_json_body
        async def async_view(request, data, name):
            return JsonResponse({name: data})

        responses: list[Any] = []
        for body in (b'{"a": 1}', b"[1]"):
            request = self.factory.post("/", data=body, content_type="application/json")
            responses += [sync_view(request, name="body"), await async_view(request, name="body")]
        results = [(response.status_code, json.loads(response.content)) for response in responses]
        invalid = (400, {"error": "The request body must be a JSON object."})
        self.assertEqual(results, [(200, {"body": {"a": 1}})] * 2 + [invalid] * 2)

    def test_parse_json_body_refuses_numbers_that_are_not_finite(self):
        """NaN and Infinity are no JSON, and a number too large for a float would become infinity."""
        for number in (b"NaN", b"Infinity", b"-Infinity", b"1e999", b"-1e999"):
            request = self.factory.post("/", data=b'{"a": [' + number + b"]}", content_type="application/json")
            with self.subTest(number), self.assertRaisesMessage(ValueError, "NaN, Infinity and numbers too large"):
                parse_json_body(request)
        request = self.factory.post("/", data=b'{"a": 1.5e300, "b": -0.0}', content_type="application/json")
        self.assertEqual(parse_json_body(request), {"a": 1.5e300, "b": 0.0})

    def test_json_body_refuses_numbers_that_are_not_finite(self):
        """The decorators answer such a body themselves, like any other invalid body."""
        view = json_body(lambda request, data: JsonResponse(data))
        response = view(self.factory.post("/", data=b'{"a": 1e999}', content_type="application/json"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("NaN, Infinity and numbers too large", json.loads(response.content)["error"])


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
