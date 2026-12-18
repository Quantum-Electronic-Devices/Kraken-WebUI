"""
Helpers shared by the JSON API views of all apps.

Conventions of the API:
 * Every endpoint requires a logged-in user. Anonymous requests get ``401`` (not a redirect to the login page).
 * Endpoints that change the sensor configuration additionally require a staff user, otherwise ``403``.
 * The admin settings (service settings and user accounts) require a superuser, otherwise ``403``.
 * Errors are returned as ``{"error": "<message>"}`` with an optional ``"details"`` key.
"""

import json
from collections.abc import Callable, Coroutine
from functools import wraps
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

# The JSON API of all apps is below this path
API_PREFIX = "/api/"


def error_response(message: str, status: int, details: Any = None) -> JsonResponse:
    """Create the JSON error response used throughout the API."""
    body: dict[str, Any] = {"error": message}
    if details is not None:
        body["details"] = details
    return JsonResponse(body, status=status)


def is_api_request(request: HttpRequest) -> bool:
    """
    Return whether ``request`` is for the JSON API. The path is taken below the sub-path the web interface may be
    served from (``KRAKEN_URL_PREFIX``).

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    bool
        True if the path starts with ``/api/``.
    """
    return request.path_info.startswith(API_PREFIX)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    """
    Report a failed CSRF check. API requests get a JSON error that names the reason, other requests a page like the
    login page, which tells that the form is stale and links to the page of the form again. Django logs the reason.

    Parameters
    ----------
    request: HttpRequest
        The rejected request.
    reason: str, default=""
        Why Django rejected the request, e.g. "CSRF token from the 'X-Csrftoken' HTTP header incorrect."

    Returns
    -------
    HttpResponse
        A ``403`` response.
    """
    if is_api_request(request):
        return error_response(
            f"The request was rejected by the CSRF protection ({reason}) Reload the page and try again.",
            status=403,
        )
    # Back to the page of the form, else to the start page; never to another site. A stale form is the usual cause:
    # the user signed in or out meanwhile, which rotates the CSRF token.
    referer = request.META.get("HTTP_REFERER", "")
    allowed = url_has_allowed_host_and_scheme(referer, {request.get_host()}, require_https=request.is_secure())
    context = {"back_url": referer if referer and allowed else reverse("web:topology")}
    return render(request, "registration/csrf_failure.html", context, status=403)


def page_not_found(request: HttpRequest, exception: Exception) -> HttpResponse:  # pylint: disable=unused-argument
    """
    Report a page or an API endpoint that does not exist (the ``handler404`` of the URL configuration). API requests
    get a JSON error, other requests a page that leads back to the topology, or to the login page if the user is not
    signed in (a page like the login page, without the site header of a signed-in user). Django logs the request.

    The message of the :class:`~django.http.Http404` is not shown: it is meant for the log, and if no URL matched, it
    names the URL patterns tried.

    Parameters
    ----------
    request: HttpRequest
        The request.
    exception: Exception
        The :class:`~django.http.Http404` raised.

    Returns
    -------
    HttpResponse
        A ``404`` response.
    """
    if is_api_request(request):
        return error_response("Not found.", status=404)
    if not request.user.is_authenticated:
        return render(request, "registration/not_found.html", status=404)
    return render(request, "404.html", status=404)


ADMIN_REQUIRED_MESSAGE = "Only administrators may use the admin settings."


def _refusal(user: Any, admin: bool = False) -> JsonResponse | None:
    """
    Return the error response for a user who may not use an API view, None for one who may: 401 for an anonymous
    user and, if the view is for admins only (`admin`), 403 for a user who is no superuser.
    """
    if not user.is_authenticated:
        return error_response("Authentication required.", status=401)
    if admin and not user.is_superuser:
        return error_response(ADMIN_REQUIRED_MESSAGE, status=403)
    return None


def api_login_required(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Return 401 instead of redirecting to the login page for anonymous API requests. Works for sync views only."""

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if (refusal := _refusal(request.user)) is not None:
            return refusal
        return view(request, *args, **kwargs)

    return wrapper


AsyncView = Callable[..., Coroutine[Any, Any, HttpResponseBase]]


def async_api_login_required(view: AsyncView) -> AsyncView:
    """
    Return 401 instead of redirecting to the login page for anonymous API requests. The async version of
    :func:`api_login_required`.

    Parameters
    ----------
    view: callable
        An async view.

    Returns
    -------
    callable
        The wrapped async view.
    """

    @wraps(view)
    async def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if (refusal := _refusal(await request.auser())) is not None:
            return refusal
        return await view(request, *args, **kwargs)

    return wrapper


def admin_required(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """
    Restrict a sync API view to superusers: anonymous requests get 401, other users 403.

    Parameters
    ----------
    view: callable
        A sync view.

    Returns
    -------
    callable
        The wrapped view.
    """

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if (refusal := _refusal(request.user, admin=True)) is not None:
            return refusal
        return view(request, *args, **kwargs)

    return wrapper


def async_admin_required(view: AsyncView) -> AsyncView:
    """
    Restrict an async API view to superusers. The async version of :func:`admin_required`.

    Parameters
    ----------
    view: callable
        An async view.

    Returns
    -------
    callable
        The wrapped async view.
    """

    @wraps(view)
    async def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if (refusal := _refusal(await request.auser(), admin=True)) is not None:
            return refusal
        return await view(request, *args, **kwargs)

    return wrapper


def staff_required_for_writes(request: HttpRequest) -> JsonResponse | None:
    """Return a 403 response if a non-staff user tries to modify data, otherwise None."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.user.is_staff:
        return error_response("Only staff users may change the configuration.", status=403)
    return None


def parse_json_body(request: HttpRequest) -> dict[str, Any]:
    """
    Parse the JSON object sent in the request body.

    Raises
    ------
    ValueError
        If the body is not valid JSON or not a JSON object.
    """
    try:
        data = json.loads(request.body or b"null")
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON: {exc.msg}") from None
    except (ValueError, RecursionError):
        # An integer with more digits than Python converts, or a body nested too deeply
        raise ValueError("Invalid JSON: a number is too long or the body is nested too deeply.") from None
    if not isinstance(data, dict):
        raise ValueError("The request body must be a JSON object.")
    return data
