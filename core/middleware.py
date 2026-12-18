"""Middleware shared by all apps."""

from typing import Any

from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.deprecation import MiddlewareMixin

from core.api import error_response, is_api_request
from service.password_change import ALLOWED_VIEWS, MUST_CHANGE_PASSWORD, session_requires_change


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
        if is_page or is_api_request(request):
            add_never_cache_headers(response)
        return response


class PasswordChangeMiddleware(MiddlewareMixin):
    """
    Keep a user who must change the password an admin set (see :mod:`service.password_change`) on the profile page:
    the other pages redirect to it, and the other API endpoints answer ``403`` with the URL of the page in
    ``details["password_change_url"]``. Requests that match no URL get their ``404`` as usual.
    """

    def process_view(
        self, request: HttpRequest, view_func: Any, view_args: Any, view_kwargs: Any  # pylint: disable=unused-argument
    ) -> HttpResponseBase | None:
        """Refuse the views other than :data:`service.password_change.ALLOWED_VIEWS` while the password must change."""
        if getattr(request.resolver_match, "view_name", None) in ALLOWED_VIEWS:
            return None
        # From the session, not the database: see service.password_change for why that is safe
        if not session_requires_change(request.session) or not request.user.is_authenticated:
            return None
        if is_api_request(request):
            return error_response(MUST_CHANGE_PASSWORD, status=403, details={"password_change_url": reverse("profile")})
        return redirect("profile")
