"""Tests of the middleware shared by all apps: no caching of the API."""

from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.http.response import HttpResponseBase
from django.test import RequestFactory, SimpleTestCase, TestCase

from core.middleware import NeverCacheApiMiddleware


class NeverCacheApiMiddlewareTests(SimpleTestCase):
    """Only the responses of the API without their own Cache-Control get the headers."""

    def process(self, path: str, response: HttpResponse) -> HttpResponseBase:
        """Run a response for a request of the path through the middleware."""
        result = NeverCacheApiMiddleware(lambda request: response)(RequestFactory().get(path))
        assert isinstance(result, HttpResponseBase)  # The middleware is synchronous here
        return result

    def test_api_responses_are_not_cached(self):
        """A JSON response of the API must not be stored by the browser."""
        response = self.process("/api/config/hosts/", HttpResponse())
        cache_control = {part.strip() for part in response["Cache-Control"].split(",")}
        self.assertTrue({"no-cache", "no-store", "must-revalidate", "private"} <= cache_control)

    def test_own_cache_control_is_kept(self):
        """A response that sets its own header keeps it."""
        response = HttpResponse()
        response["Cache-Control"] = "no-cache"
        self.assertEqual(self.process("/api/config/schema/", response)["Cache-Control"], "no-cache")

    def test_pages_are_not_changed(self):
        """Pages and static files keep their caching."""
        self.assertFalse(self.process("/config/hosts/", HttpResponse()).has_header("Cache-Control"))


class NeverCacheApiSettingsTests(TestCase):
    """The middleware is installed."""

    def test_api_response_of_the_server(self):
        """A real API request, here one that is refused, is not cached."""
        response = self.client.get("/api/config/schema/")
        self.assertIn("no-store", response["Cache-Control"])
        user = get_user_model().objects.create_user("viewer", password="pw")
        self.client.force_login(user)
        self.assertIn("no-store", self.client.get("/api/config/schema/")["Cache-Control"])
