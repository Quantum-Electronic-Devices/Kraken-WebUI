"""Middleware shared by all apps."""

from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.middleware.gzip import GZipMiddleware
from django.utils.cache import add_never_cache_headers
from django.utils.deprecation import MiddlewareMixin

# The JSON API of all apps is below this path
API_PREFIX = "/api/"


class NeverCacheApiMiddleware(MiddlewareMixin):
    """
    Forbid browsers to cache the responses of the API.

    Without a ``Cache-Control`` header, browsers may serve a GET of the API from their cache, e.g. after the back
    button, and show data that was changed in the meantime. Responses that set their own ``Cache-Control``, like the
    event streams, are left alone.
    """

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        """Add the headers that prevent caching to the responses of the API."""
        if request.path_info.startswith(API_PREFIX) and not response.has_header("Cache-Control"):
            add_never_cache_headers(response)
        return response


class NoStreamGZipMiddleware(GZipMiddleware):
    """
    Compress the responses like :class:`django.middleware.gzip.GZipMiddleware`, but not the streaming ones, i.e. the
    event streams.

    Django 6.1 does not close the generator that compresses a streaming response if the client disconnects while a
    part is sent (Django ticket #37066, fixed in Django 6.2): the garbage collector finalizes its buffer and the gzip
    file in any order, and Python prints "Exception ignored in: <gzip on ...> ... I/O operation on closed file" for
    every such stream. Compressing an event stream gains little anyway, as every event is flushed on its own.
    """

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        """Compress the response unless it is streamed."""
        if response.streaming:
            return response
        return super().process_response(request, response)
