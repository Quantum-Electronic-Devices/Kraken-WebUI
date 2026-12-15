"""Tests of the middleware shared by all apps: no caching of the API, no compression of the event streams."""

import asyncio
import gzip

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.test import RequestFactory, SimpleTestCase, TestCase

from core.middleware import NeverCacheApiMiddleware, NoStreamGZipMiddleware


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
        """The event streams set their own header."""
        stream = HttpResponse()
        stream["Cache-Control"] = "no-cache"
        self.assertEqual(self.process("/api/config/stream/", stream)["Cache-Control"], "no-cache")

    def test_pages_are_not_changed(self):
        """Pages and static files keep their caching."""
        self.assertFalse(self.process("/config/hosts/", HttpResponse()).has_header("Cache-Control"))


class NoStreamGZipMiddlewareTests(SimpleTestCase):
    """The responses are compressed, but not the event streams (Django ticket #37066)."""

    def process(self, response: HttpResponseBase) -> HttpResponseBase:
        """Run a response for a request that accepts gzip through the middleware."""
        request = RequestFactory().get("/api/", headers={"accept-encoding": "gzip"})
        result = NoStreamGZipMiddleware(lambda request: response)(request)
        assert isinstance(result, HttpResponseBase)  # The middleware is synchronous here
        return result

    def test_responses_are_compressed(self):
        """A response that is large enough is compressed."""
        response = self.process(HttpResponse(b"x" * 1000))
        self.assertEqual(response["Content-Encoding"], "gzip")
        assert isinstance(response, HttpResponse)
        self.assertEqual(gzip.decompress(response.content), b"x" * 1000)

    def test_streams_are_not_compressed(self):
        """The content of a streaming response is passed on as it is, so there is no gzip file to finalize."""

        async def events():
            yield b"data: x\n\n"

        response = self.process(StreamingHttpResponse(events(), content_type="text/event-stream"))
        self.assertFalse(response.has_header("Content-Encoding"))
        assert isinstance(response, StreamingHttpResponse)

        async def read():
            return [part async for part in response]

        self.assertEqual(asyncio.run(read()), [b"data: x\n\n"])


class NeverCacheApiSettingsTests(TestCase):
    """The middleware is installed."""

    def test_api_response_of_the_server(self):
        """A real API request, here one that is refused, is not cached."""
        response = self.client.get("/api/config/schema/")
        self.assertIn("no-store", response["Cache-Control"])
        user = get_user_model().objects.create_user("viewer", password="pw")
        self.client.force_login(user)
        self.assertIn("no-store", self.client.get("/api/config/schema/")["Cache-Control"])

    def test_streams_are_not_compressed_by_the_server(self):
        """Only the compression that leaves out the streams is installed."""
        self.assertIn("core.middleware.NoStreamGZipMiddleware", settings.MIDDLEWARE)
        self.assertNotIn("django.middleware.gzip.GZipMiddleware", settings.MIDDLEWARE)
