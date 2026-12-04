"""Middleware shared by all apps."""

from django.http import HttpRequest
from django.http.response import HttpResponseBase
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
