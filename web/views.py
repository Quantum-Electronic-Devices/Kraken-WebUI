"""
Page shells of the web interface.

Each page renders the site layout and a mount element that carries the URLs of the JSON API endpoints in ``data-*``
attributes. The page's JavaScript module (``static/js/pages/<page>.js``) reads them and renders the content, so the
views stay thin and all data access goes through the tested API. The account pages (login and profile) are plain
Django forms rendered on the server.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.http.response import HttpResponseBase
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.csp import CSP
from django.views.decorators.cache import never_cache
from django.views.decorators.csp import csp_override
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from configdb.schema import COLLECTIONS
from core.api import api_login_required, error_response, json_body
from core.login_puzzle import NONCES_PER_FUNCTION, InvalidProof
from core.login_queue import LOGIN_PUZZLE, LOGIN_QUEUE, Busy
from service import effective, mail, verification
from service.password_change import (
    SESSION_FLAG,
    nonce_is_valid,
    password_nonce,
    session_requires_change,
    set_must_change_password,
)
from service.users import admin_change, record_change
from web.forms import ACCOUNT_CHANGED, PROFILE_FIELDS, LimitedPasswordChangeForm, ProfileForm
from web.live_line import config_live_line, profile_live_line

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 24 * 60 * 60
WRONG_CREDENTIALS = (
    "Please enter a correct username or email address and password. The username and the password are case-sensitive."
)
LOGIN_BUSY = "Too many sign-in attempts at the moment. Your password was not checked. Please try again in a minute."


class LoginView(auth_views.LoginView):
    """
    The login page. Without "keep me signed in" the session ends when the browser is closed, with it the session lasts
    the effective ``session_days`` (see :mod:`service.effective`). A changed session length applies to future logins.
    A signed-in user is sent on, to the page in ``next`` or else to the topology (``LOGIN_REDIRECT_URL``).
    """

    redirect_authenticated_user = True

    def form_invalid(self, form: Any) -> HttpResponse:
        return self.render_to_response(self.get_context_data(form=form, error=WRONG_CREDENTIALS), status=401)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        # "Forgot your password?" only while the web interface can send emails, see web.password_reset
        return super().get_context_data(**kwargs) | {"password_reset": mail.is_configured()}

    def form_valid(self, form: Any) -> HttpResponse:
        response = super().form_valid(form)
        if self.request.POST.get("remember_me"):
            self.request.session.set_expiry(effective.value("session_days") * SECONDS_PER_DAY)
        else:
            self.request.session.set_expiry(0)
        return response


_login_page = LoginView.as_view()

# The browser solves the puzzles with WebAssembly (static/js/login/)
LOGIN_CSP: dict[str, Any] = settings.SECURE_CSP | {"script-src": [CSP.SELF, CSP.WASM_UNSAFE_EVAL]}


@never_cache
async def login_params(request: HttpRequest) -> JsonResponse:  # pylint: disable=unused-argument
    """
    What the login page needs to solve a puzzle (:mod:`core.login_puzzle`): the seed, the suggested effort (0: no
    puzzle needed) and the limits of the client.
    """
    now = asyncio.get_running_loop().time()
    seed = LOGIN_PUZZLE.seed(now)
    expires = timezone.now() + timedelta(seconds=seed.created + LOGIN_PUZZLE.seed_lifetime - now)
    return JsonResponse(
        {
            "algorithm": "hashwx",
            "nonces_per_function": NONCES_PER_FUNCTION,
            "seed": seed.value.hex(),
            "seed_expires_at": expires.isoformat(),
            "suggested_effort": LOGIN_QUEUE.publisher.suggested(now),
            "smallest_effort": LOGIN_PUZZLE.smallest_effort,
            "solving_budget": settings.LOGIN_SOLVING_BUDGET,
            "resend_pause": settings.LOGIN_RESEND_PAUSE,
        }
    )


@csp_override(LOGIN_CSP)
@sensitive_post_parameters()  # All of them: error reports contain nothing of the request
async def login(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
    """
    The login page (:class:`LoginView`). Every attempt waits for its turn in :data:`core.login_queue.LOGIN_QUEUE`, so
    at most one password is checked per second. Nothing is looked up in the database before.

    The script of the page asks for JSON: ``200`` with the page to open next, ``401`` for wrong credentials, ``503``
    with the suggested effort if the password was not checked because there are too many attempts, and ``400`` for an
    invalid proof of work. Without the script the browser sends the form itself, without a proof, and gets pages.
    """
    if request.method != "POST":
        return await sync_to_async(_login_page)(request, *args, **kwargs)
    is_script = request.get_preferred_type(["text/html", "application/json"]) == "application/json"
    now = asyncio.get_running_loop().time()
    # Read like the form reads it (stripped, NFKC-normalized), as the client has done it for the proof
    username = str(LoginView.form_class().fields["username"].to_python(request.POST.get("username", "")))
    try:
        await LOGIN_QUEUE.wait_turn(LOGIN_PUZZLE.check(username, request.POST, now))
    except InvalidProof as exc:
        return error_response(f"Invalid proof of work: {exc}.", status=400)
    except Busy:
        if not is_script:
            # Without the request: the context of a page would look up the session
            busy = HttpResponse(render_to_string("registration/login_busy.html", {"error": LOGIN_BUSY}), status=503)
        else:
            effort = LOGIN_QUEUE.publisher.suggested(asyncio.get_running_loop().time())
            busy = JsonResponse({"error": LOGIN_BUSY, "suggested_effort": effort}, status=503)
        # Django would log every one as an error. The queue logs once a minute how many there were.
        busy._has_been_logged = True  # type: ignore[attr-defined]  # pylint: disable=protected-access
        return busy
    response = await sync_to_async(_login_page)(request, *args, **kwargs)
    if not is_script:
        return response
    if isinstance(response, HttpResponseRedirect):
        return JsonResponse({"redirect": response.url})
    return error_response(WRONG_CREDENTIALS, status=401)


# The fields of the password change, see LimitedPasswordChangeForm
PASSWORD_FIELDS = ("old_password", "new_password1", "new_password2")
# The fields with a password, kept out of the error reports
SECRET_FIELDS = (*PASSWORD_FIELDS, "current_password")
# The names of the profile fields in the messages of the page
FIELD_NAMES = {"first_name": "first name", "last_name": "last name", "email": "email"}
# The text next to the save button if a field is invalid
NOT_SAVED = "Not saved: correct the marked fields."


@dataclass
class ProfileSave:
    """The forms of a save of the profile page and its result, see :func:`save_profile`."""

    profile_form: ProfileForm
    password_form: LimitedPasswordChangeForm
    result: str | None
    password_changed: bool = False


def _store_profile(
    request: HttpRequest, profile_form: ProfileForm, password_form: LimitedPasswordChangeForm | None, nonce: str
) -> list[str] | None:
    """
    Store the valid forms of :func:`save_profile`, the password if its form is given. Returns the changed profile
    fields, or None if nothing was stored because the `nonce` of the new password is void.
    """
    user: Any = request.user
    # One transaction: the WebSocket connections check the session and the admins get the users once it is committed
    # (realtime.signals), with the new session key and the last change of the user accounts. It takes turns with the
    # changes of the admins, so that neither undoes the other
    with admin_change():
        if password_form is not None and not nonce_is_valid(user, nonce):
            return None
        changed = profile_form.save()
        if password_form is not None:
            password_form.save()
            update_session_auth_hash(request, password_form.user)  # Changing the password must not log out
            set_must_change_password(user, False)  # The user chose this one
            request.session.pop(SESSION_FLAG, None)
        if "email" in changed:
            # An address the user enters counts as confirmed only once the user opens the link mailed to it. That
            # includes the own address in another case: the local part of an address is case-sensitive (RFC 5321), so
            # it is another address that may reach another mailbox (it also needs the password, see
            # ProfileForm.email_changes)
            verification.set_verified(user, not user.email)
        if changed or password_form is not None:
            record_change(user)
    return changed


def save_profile(request: HttpRequest, data: Any) -> ProfileSave:
    """
    Save the profile of the signed-in user: the name and the email address, and a new password.

    The email address must not belong to another user, and a new address needs the current password (see
    :class:`web.forms.ProfileForm`). A new address is not confirmed until the user opens the link mailed to it (see
    :mod:`service.verification`). The password is only changed if one of its fields is filled in: the new password
    needs the current one and must pass the password validators; changing it keeps the user signed in, and the user
    need no longer change a password an admin set (see :mod:`service.password_change`). Nothing is saved while a
    field is invalid, and only a save that would otherwise succeed costs a check of the old or the current password.
    A new password also needs the nonce of the page (:func:`service.password_change.password_nonce`): nothing is saved
    if the password was changed or the account deactivated since the page was loaded, up to the moment of the save.

    Parameters
    ----------
    request: HttpRequest
        The request of the signed-in user.
    data: Mapping
        The fields of the form of the profile page, with the values it was loaded with (``base_<field>``).

    Returns
    -------
    ProfileSave
        The bound forms, and the text shown next to the save button if it was saved, else None.
    """
    user: Any = request.user  # Signed in, see the views
    wants_password = any(data.get(name) for name in PASSWORD_FIELDS)
    # Only a save that would otherwise succeed costs a check of a password (PASSWORD_CHECKS_PER_USER): first
    # everything that costs none, both forms at once so that all errors are shown, then the old password of the
    # password change, then the current password of a new email address
    profile_form = ProfileForm(user, data, check_password=False)
    password_form = LimitedPasswordChangeForm(user, data, check_password=False) if wants_password else None
    valid = profile_form.is_valid() and (password_form is None or password_form.is_valid())
    if valid and password_form is not None:
        password_form = LimitedPasswordChangeForm(user, data)
        valid = password_form.is_valid()
    if valid:
        profile_form = ProfileForm(user, data)
        valid = profile_form.is_valid()
    if password_form is None:
        password_form = LimitedPasswordChangeForm(user)
    if not valid:
        return ProfileSave(profile_form, password_form, None)
    nonce = data.get("password_nonce", "")
    changed = _store_profile(request, profile_form, password_form if wants_password else None, nonce)
    if changed is None:
        password_form.add_error(None, ACCOUNT_CHANGED)
        return ProfileSave(profile_form, password_form, None)
    if changed:
        logger.info("web: %s changed their profile: %s", user.get_username(), ", ".join(changed))
    result = "Saved" if changed else "No changes to save"
    if "email" in changed:
        if user.email:
            sent = verification.send_confirmation(request, user)
            result += (
                f" · open the link sent to {user.email} to confirm it" if sent else " · the email is not confirmed"
            )
    if wants_password:
        logger.info("web: %s changed their password", user.get_username())
        result = "Saved, the password was changed"
    if profile_form.merged:
        # The values changed by someone else since the page was loaded are shown now
        merged = ", ".join(FIELD_NAMES[name] for name in profile_form.merged)
        result += f" · changed meanwhile by someone else: {merged}"
    return ProfileSave(profile_form, password_form, result, password_changed=wants_password)


@sensitive_post_parameters(*SECRET_FIELDS)
@require_http_methods(["GET", "POST"])
@login_required
def profile(request: HttpRequest) -> HttpResponse:
    """
    The profile of the signed-in user, see :func:`save_profile`. A user who must change the password an admin set (see
    :mod:`service.password_change`) is led here and gets a notice above the form.

    The page is one form with one save button, like the admin page. Its script saves it with :func:`profile_api`
    without leaving the page, and merges the changes saved meanwhile into the form (static/js/pages/profile.js).
    Without the script, the form is posted here: a successful save redirects back to the page, which shows the result
    next to the save button.
    """
    user: Any = request.user  # Signed in, see login_required
    profile_form = ProfileForm(user)
    password_form = LimitedPasswordChangeForm(user)
    status = None
    if request.method == "POST":
        saved = save_profile(request, request.POST)
        if saved.result is not None:
            messages.success(request, saved.result)
            return redirect("profile")
        profile_form, password_form, status = saved.profile_form, saved.password_form, NOT_SAVED
    context = {
        "profile_form": profile_form,
        "password_form": password_form,
        "status": status,
        "email_verified": verification.is_verified(user),
        "password_nonce": password_nonce(user),
        "must_change_password": session_requires_change(request.session),
        "live": profile_live_line(),
        "breadcrumbs": [{"label": "Profile"}],
        "nav": "profile",
    }
    return render(request, "web/profile.html", context)


@sensitive_post_parameters(*SECRET_FIELDS)
@require_http_methods(["PATCH"])
@api_login_required
@json_body
def profile_api(request: HttpRequest, body: dict[str, Any]) -> HttpResponse:
    """
    ``PATCH api/profile/`` with the fields of the profile page as a JSON object (see :func:`save_profile`): the
    profile fields, the values the page was loaded with (``base_<field>``), the current password for a new email
    address (``current_password``), the password fields and the nonce of a new password (``password_nonce``), all
    strings. A profile field that is left out keeps its
    value.

    Returns ``{"message": str, "values": {...}, "password_changed": bool, "password_nonce": str}``: the text shown next
    to the save button, the current values of the profile fields, whether the password was changed, which changes the
    session key, and the nonce for the next new password.
    A ``422`` has the errors per field in ``details["errors"]`` (``__all__`` for the errors of no field), the values
    to show and the new base of the merge in ``details["values"]`` and ``details["base"]``, and the fields that took
    a value changed meanwhile in ``details["merged"]``.
    """
    # A profile field the request does not name keeps its value, as a PATCH promises: the form would clear it
    stored = {name: getattr(request.user, name) for name in PROFILE_FIELDS}
    data = stored | {name: value for name, value in body.items() if isinstance(value, str)}
    saved = save_profile(request, data)
    profile_form = saved.profile_form
    if saved.result is None:
        errors = {**saved.password_form.errors.get_json_data(), **profile_form.errors.get_json_data()}
        details = {
            "errors": {name: [error["message"] for error in items] for name, items in errors.items()},
            "values": {name: profile_form.data.get(name, "") for name in PROFILE_FIELDS},
            "merged": profile_form.merged,
            "base": profile_form.base,
        }
        return error_response(NOT_SAVED, status=422, details=details)
    return JsonResponse(
        {
            "message": saved.result,
            "values": profile_form.base,
            "email_verified": verification.is_verified(request.user),
            "password_changed": saved.password_changed,
            "password_nonce": password_nonce(request.user),
        }
    )


@require_POST
@api_login_required
def profile_confirmation(request: HttpRequest) -> HttpResponse:
    """
    ``POST api/profile/confirmation/`` mails the link that confirms the email address of the signed-in user again.

    Returns ``{"message": str}``. A ``409`` if there is nothing to confirm or no email can be sent (no SMTP server or
    sender, or the limit of emails to the address is reached).
    """
    user: Any = request.user  # Signed in, see api_login_required
    if not user.email or verification.is_verified(user):
        return error_response("Your email address needs no confirmation.", status=409)
    if not verification.send_confirmation(request, user):
        return error_response("Cannot send the link now. Try again later or ask an admin.", status=409)
    logger.info("web: %s asked for the link to confirm their email address", user.get_username())
    return JsonResponse({"message": f"Sent the link to {user.email}"})


@require_http_methods(["GET", "POST"])
def confirm_email(request: HttpRequest, token: str) -> HttpResponse:
    """
    The link mailed to confirm an email address, see :mod:`service.verification`. No sign-in is needed.

    ``GET`` shows a button that confirms the address with a ``POST``; opening the link confirms nothing, as mail
    scanners open the links in emails. A void link, and the link of an address that is confirmed already, show the
    result at once.
    """
    if request.method == "GET":
        user = verification.user_of(token)
        if user is not None and not verification.is_verified(user):
            return render(request, "registration/email_confirm.html", {"pending_user": user})
    else:
        user = verification.confirm(token)
        if user is not None:
            logger.info("web: %s confirmed their email address", user.get_username())
    return render(request, "registration/email_confirmed.html", {"confirmed_user": user})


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
    """The sensor topology graph, built from the configuration, with the "Live" line of the configuration lists."""
    context = {"nav": "topology", "breadcrumbs": [{"label": "Topology"}], "live": config_live_line()}
    return render(request, "web/topology.html", context)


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
    """
    The editor of one configuration document. Without ``doc_id`` a new document is created; only editors and admins
    may, so viewers are sent to the list instead of a form they cannot save.
    """
    spec = _spec_or_404(slug)
    if doc_id is None and not request.user.is_staff:
        return redirect("web:config-list", slug)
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
