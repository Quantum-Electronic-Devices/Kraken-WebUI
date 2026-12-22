"""
Page shells of the admin pages: the service settings, the backups and the user accounts. Admins (superusers) only.

Like :mod:`web.views`, the views only render the layout and a mount element with the URLs of the JSON API
(:mod:`service.views`, :mod:`service.backup_views`); ``static/js/pages/admin_settings.js``,
``static/js/pages/admin_backup.js`` and ``static/js/pages/admin_users.js`` render the content.
Anonymous users are redirected to the login page, other users get 403.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.defaults import permission_denied

from core.bodylimit import body_limit
from service import effective, mail
from web.live_line import settings_live_line, users_live_line


def admin_page(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Restrict a page to admins: anonymous users are sent to the login page, other users get 403."""

    @wraps(view)
    def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not request.user.is_superuser:
            # The 403 page of Django, returned instead of raised: a raised PermissionDenied is logged with its traceback
            return permission_denied(request, PermissionDenied("Only administrators may use the admin pages."))
        return view(request, *args, **kwargs)

    return login_required(wrapper)


def _context(tab: str, label: str) -> dict[str, Any]:
    return {
        "nav": "admin",
        "admin_tab": tab,
        "user_count": get_user_model().objects.count(),
        "breadcrumbs": [{"label": "Admin", "url": reverse("web:admin")}, {"label": label}],
    }


@admin_page
def index(request: HttpRequest) -> HttpResponse:  # pylint: disable=unused-argument
    """Redirect to the service settings."""
    return redirect("web:admin-settings")


@admin_page
def settings_page(request: HttpRequest) -> HttpResponse:
    """The service settings, see :mod:`service.effective`."""
    context = _context("settings", "Service settings") | {"live": settings_live_line()}
    return render(request, "web/admin_settings.html", context)


@admin_page
def backup_page(request: HttpRequest) -> HttpResponse:
    """
    The backups of the configuration database and of the table ``sensors`` of the sensor data database, see
    :mod:`service.backup_views`. The page refuses a larger file than the server accepts itself.
    """
    context = _context("backup", "Backup") | {
        "data_database_configured": bool(effective.data_database_settings()["host"]),
        "max_file_size": body_limit(reverse("service:restore-config")),
    }
    return render(request, "web/admin_backup.html", context)


@admin_page
def users_page(request: HttpRequest) -> HttpResponse:
    """
    The user accounts and their roles, updated live (static/js/pages/admin_users.js). The page offers the welcome email
    of a new user while emails can be sent.
    """
    context = _context("users", "Users and roles") | {
        "live": users_live_line(),
        "mail_configured": mail.is_configured(),
    }
    return render(request, "web/admin_users.html", context)
