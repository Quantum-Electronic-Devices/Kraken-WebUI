"""
Page shells of the web interface.

Each page renders the site layout and a mount element that carries the URLs of the JSON API endpoints in ``data-*``
attributes. The page's JavaScript module (``static/js/pages/<page>.js``) reads them and renders the content, so the
views stay thin and all data access goes through the tested API. The account pages (login and profile) are plain
Django forms rendered on the server.
"""

import logging
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from uuid import UUID

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from configdb.schema import COLLECTIONS
from service import effective
from web.forms import ProfileForm
from web.live_line import config_live_line, profile_live_line

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 24 * 60 * 60


def app_version() -> str:
    """Return the installed version of the web interface or "dev" when running from a source checkout."""
    try:
        return version("kraken-webui")
    except PackageNotFoundError:
        return "dev"


class LoginView(auth_views.LoginView):
    """
    The login page. Without "keep me signed in" the session ends when the browser is closed, with it the session lasts
    the effective ``session_days`` (see :mod:`service.effective`). A changed session length applies to future logins.
    """

    extra_context = {"version": app_version()}

    def form_valid(self, form: Any) -> HttpResponse:
        response = super().form_valid(form)
        if self.request.POST.get("remember_me"):
            self.request.session.set_expiry(effective.value("session_days") * SECONDS_PER_DAY)
        else:
            self.request.session.set_expiry(0)
        return response


# The fields of the password change, see PasswordChangeForm
PASSWORD_FIELDS = ("old_password", "new_password1", "new_password2")
# The names of the profile fields in the messages of the page
FIELD_NAMES = {"first_name": "first name", "last_name": "last name", "email": "email"}


@sensitive_post_parameters(*PASSWORD_FIELDS)
@require_http_methods(["GET", "POST"])
@login_required
def profile(request: HttpRequest) -> HttpResponse:
    """
    The profile of the signed-in user: the name and the email address, and a new password.

    The page is one form with one save button, like the admin page. The email address must not belong to another user
    (see :class:`web.forms.ProfileForm`). The password is only changed if one of its fields is filled in: the new
    password needs the current one and must pass the password validators; changing it keeps the user signed in. Nothing
    is saved while a field is invalid. A successful save redirects back to the page, which shows the result next to the
    save button. The page merges the changes saved meanwhile into its form (static/js/pages/profile.js).
    """
    user: Any = request.user  # Signed in, see login_required
    profile_form = ProfileForm(user)
    password_form = PasswordChangeForm(user)
    status = None
    if request.method == "POST":
        profile_form = ProfileForm(user, request.POST)
        wants_password = any(request.POST.get(name) for name in PASSWORD_FIELDS)
        if wants_password:
            password_form = PasswordChangeForm(user, request.POST)
        # Validate both forms, so that all errors are shown at once
        valid = [profile_form.is_valid(), password_form.is_valid() if wants_password else True]
        if all(valid):
            changed = profile_form.save()
            if changed:
                logger.info("web: %s changed their profile: %s", user.get_username(), ", ".join(changed))
            result = "Saved." if changed else "Nothing changed."
            if wants_password:
                password_form.save()
                update_session_auth_hash(request, password_form.user)  # Changing the password must not log out
                logger.info("web: %s changed their password", user.get_username())
                result = "Saved, the password was changed."
            if profile_form.merged:
                # The values changed by someone else since the page was loaded are shown now
                merged = ", ".join(FIELD_NAMES[name] for name in profile_form.merged)
                result += f" Changed meanwhile by someone else: {merged}."
            messages.success(request, result)
            return redirect("profile")
        status = "Not saved: correct the marked fields."
    context = {
        "profile_form": profile_form,
        "password_form": password_form,
        "status": status,
        "live": profile_live_line(),
        "breadcrumbs": [{"label": "Profile"}],
        "nav": "profile",
    }
    return render(request, "web/profile.html", context)


def _collections() -> list[dict[str, str]]:
    """The collection tabs of the configuration pages."""
    return [
        {"slug": spec.slug, "label": spec.label, "url": reverse("web:config-list", args=[spec.slug])}
        for spec in COLLECTIONS.values()
    ]


def _spec_or_404(slug: str) -> Any:
    try:
        return COLLECTIONS[slug]
    except KeyError:
        raise Http404(f"Unknown collection {slug!r}.") from None


@login_required
def topology(request: HttpRequest) -> HttpResponse:
    """The sensor topology graph."""
    return render(request, "web/topology.html", {"nav": "topology", "breadcrumbs": [{"label": "Topology"}]})


@login_required
def live(request: HttpRequest) -> HttpResponse:
    """The live data plots. ``?topic=`` preselects channels."""
    context = {
        "nav": "live",
        "selected_topics": request.GET.getlist("topic"),
        "breadcrumbs": [{"label": "Live data"}],
    }
    return render(request, "web/live.html", context)


@login_required
def config(request: HttpRequest) -> HttpResponse:  # pylint: disable=unused-argument
    """Redirect to the first configuration collection."""
    return redirect("web:config-list", slug=next(iter(COLLECTIONS)))


@login_required
def config_list(request: HttpRequest, slug: str) -> HttpResponse:
    """The list of documents of one configuration collection."""
    spec = _spec_or_404(slug)
    context = {
        "nav": "config",
        "spec": spec,
        "collections": _collections(),
        "breadcrumbs": [{"label": "Configuration", "url": reverse("web:config")}, {"label": spec.label}],
        "live": config_live_line(),
    }
    return render(request, "web/config_list.html", context)


@login_required
def config_edit(request: HttpRequest, slug: str, doc_id: UUID | None = None) -> HttpResponse:
    """The editor of one configuration document. Without ``doc_id`` a new document is created."""
    spec = _spec_or_404(slug)
    context = {
        "nav": "config",
        "spec": spec,
        "doc_id": doc_id,
        # The database sections of the channels are greyed out without a sensor data database
        "data_db": effective.data_database_settings()["host"] is not None,
        "breadcrumbs": [
            {"label": "Configuration", "url": reverse("web:config")},
            {"label": spec.label, "url": reverse("web:config-list", args=[slug])},
            {"label": "New" if doc_id is None else "Edit"},
        ],
    }
    return render(request, "web/config_edit.html", context)
