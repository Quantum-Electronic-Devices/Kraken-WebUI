"""Middleware shared by all apps."""

from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils.cache import add_never_cache_headers
from django.utils.deprecation import MiddlewareMixin

# The JSON API of all apps is below this path
API_PREFIX = "/api/"


class NeverCacheMiddleware(MiddlewareMixin):
    """
    Forbid browsers to cache the pages and the responses of the API.

    Without a ``Cache-Control`` header, browsers keep the responses and show them again from their cache, e.g. after
    the back button: a page then shows the data it was rendered with, such as a role that was changed in the meantime,
    and the API returns data that has changed. Pages are rendered for the signed-in user and carry a CSRF token, so
    none of them may come from the cache. Responses that set their own ``Cache-Control`` are left alone; the static
    files are served before this middleware (see ``MIDDLEWARE`` in ``config/settings.py``) and keep their caching.
    """

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        """Add the headers that prevent caching to the pages and the responses of the API."""
        if response.has_header("Cache-Control"):
            return response
        is_page = response.get("Content-Type", "").startswith("text/html")
        if is_page or request.path_info.startswith(API_PREFIX):
            add_never_cache_headers(response)
        return response
