"""Tests of the middleware shared by all apps: no caching of the pages and the API, and the order of the middleware."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.test import RequestFactory, SimpleTestCase, TestCase

from core.middleware import NeverCacheMiddleware


class NeverCacheMiddlewareTests(SimpleTestCase):
    """The pages and the responses of the API without their own Cache-Control get the headers."""

    def process(self, path: str, response: HttpResponse) -> HttpResponseBase:
        """Run a response for a request of the path through the middleware."""
        result = NeverCacheMiddleware(lambda request: response)(RequestFactory().get(path))
        assert isinstance(result, HttpResponseBase)  # The middleware is synchronous here
        return result

    def assert_never_cached(self, response: HttpResponseBase) -> None:
        """The browser must neither store nor reuse the response."""
        cache_control = {part.strip() for part in response["Cache-Control"].split(",")}
        self.assertTrue({"no-cache", "no-store", "must-revalidate", "private"} <= cache_control)

    def test_api_responses_are_not_cached(self):
        """A JSON response of the API must not be stored by the browser."""
        self.assert_never_cached(self.process("/api/config/hosts/", JsonResponse({})))

    def test_pages_are_not_cached(self):
        """
        A page must not come from the cache either, e.g. after the back button: it would show the data it was rendered
        with, such as an old role.
        """
        self.assert_never_cached(self.process("/accounts/profile/", HttpResponse()))
        self.assert_never_cached(self.process("/accounts/login/", HttpResponse(content_type="text/html")))

    def test_own_cache_control_is_kept(self):
        """A response that sets its own header keeps it."""
        response = HttpResponse()
        response["Cache-Control"] = "no-cache"
        self.assertEqual(self.process("/api/config/schema/", response)["Cache-Control"], "no-cache")
        response = HttpResponse()
        response["Cache-Control"] = "max-age=60"
        self.assertEqual(self.process("/config/hosts/", response)["Cache-Control"], "max-age=60")

    def test_other_responses_are_not_changed(self):
        """Responses that are no page and not from the API keep their caching, e.g. a file a view returns."""
        response = HttpResponse(content_type="image/svg+xml")
        self.assertFalse(self.process("/favicon.svg", response).has_header("Cache-Control"))


class NeverCacheSettingsTests(TestCase):
    """The middleware is installed."""

    def test_api_response_of_the_server(self):
        """A real API request, here one that is refused, is not cached."""
        response = self.client.get("/api/config/schema/")
        self.assertIn("no-store", response["Cache-Control"])
        user = get_user_model().objects.create_user("viewer", password="pw")
        self.client.force_login(user)
        self.assertIn("no-store", self.client.get("/api/config/schema/")["Cache-Control"])

    def test_pages_of_the_server(self):
        """The pages of a signed-in user and the login page are not cached; the static files keep their caching."""
        self.assertIn("no-store", self.client.get("/accounts/login/")["Cache-Control"])
        user = get_user_model().objects.create_user("viewer", password="pw")
        self.client.force_login(user)
        self.assertIn("no-store", self.client.get("/accounts/profile/")["Cache-Control"])
        self.assertIn("no-store", self.client.get("/live/")["Cache-Control"])
        # The static files are answered before this middleware sees them
        middleware = settings.MIDDLEWARE
        static = middleware.index("servestatic.middleware.ServeStaticMiddleware")
        self.assertLess(static, middleware.index("core.middleware.NeverCacheMiddleware"))


class MiddlewareOrderTests(SimpleTestCase):
    """The static files are served before the responses are compressed."""

    def test_static_files_are_not_compressed(self):
        """
        ServeStatic answers conditional and range requests itself (304, 206): GZipMiddleware must not see these
        responses, a compressed body breaks their Content-Length ("Too much data for declared Content-Length" on a
        reload) and Content-Range.
        """
        middleware = settings.MIDDLEWARE
        static = middleware.index("servestatic.middleware.ServeStaticMiddleware")
        self.assertEqual(static, middleware.index("django.middleware.security.SecurityMiddleware") + 1)
        self.assertLess(static, middleware.index("django.middleware.gzip.GZipMiddleware"))
