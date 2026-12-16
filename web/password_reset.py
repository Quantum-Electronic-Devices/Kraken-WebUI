"""
"Forgot your password?": a link mailed to the address of an account sets a new password.

The pages are shown like the login page. The link uses Django's one-time tokens (:mod:`django.contrib.auth.tokens`):
it is void once the password or the last sign-in changes, and after ``settings.PASSWORD_RESET_TIMEOUT`` (30 minutes).

A link is only mailed to an active user whose address is confirmed (see :mod:`service.verification`) and belongs to
no other user, ignoring the case. The page always tells that a link was sent "if an account exists", so it does not
reveal which addresses have an account, and the email is sent in the background, so it takes about as long either
way. A client may ask for :data:`REQUESTS_PER_IP` links per hour; an address gets at most the emails of
:data:`service.verification.MAILS_PER_ADDRESS`. The page is only offered while the web interface can send emails.
"""

import logging
from typing import Any

from django import forms
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.tokens import default_token_generator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.decorators.http import require_http_methods

from core.ratelimit import RateLimit
from core.version import app_version
from service import mail, verification

logger = logging.getLogger(__name__)

# The links a client may ask for per hour
REQUESTS_PER_IP = RateLimit(3, 60 * 60)

SUBJECT = "Reset your Kraken password"
BODY = """Hello {name},

someone asked to reset the password of your Kraken account {username}. Set a new password by opening this link \
within 30 minutes:

{url}

If you did not ask for it, you can ignore this email: your password stays the same.
"""


class PasswordResetRequestForm(forms.Form):
    """The email address of the account."""

    email = forms.EmailField(label="Email", max_length=254)

    def user(self) -> Any:
        """
        Return the user to send the link to: the only active user with the address, if it is confirmed and the user has
        a password. None otherwise. The form must be valid.
        """
        users = list(
            get_user_model()
            .objects.filter(email__iexact=self.cleaned_data["email"], is_active=True)
            .select_related("kraken_profile")[:2]
        )
        if len(users) != 1 or not verification.is_verified(users[0]) or not users[0].has_usable_password():
            return None
        return users[0]


def send_link(request: HttpRequest, user: Any) -> bool:
    """Mail the link that sets a new password to the user, unless the limit of the address is reached."""
    if not verification.allow_mail(user.email):
        return False
    path = reverse(
        "password-reset-confirm",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": default_token_generator.make_token(user),
        },
    )
    body = BODY.format(
        name=user.get_full_name() or user.get_username(),
        username=user.get_username(),
        url=mail.absolute_url(request, path),
    )
    return mail.send(user.email, SUBJECT, body)


def _context(**values: Any) -> dict[str, Any]:
    return {"version": app_version(), **values}


@require_http_methods(["GET", "POST"])
def password_reset(request: HttpRequest) -> HttpResponse:
    """Ask for the link that sets a new password, see the module docstring."""
    if not mail.is_configured():
        # Also when an admin removed the email settings while the form was open: no 404 for a form that was shown
        return render(request, "registration/password_reset_unavailable.html", _context(), status=503)
    form = PasswordResetRequestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        client = request.META.get("REMOTE_ADDR", "")
        if not REQUESTS_PER_IP.hit(client):
            logger.warning("web: too many password reset requests from %s", client)
        elif (user := form.user()) is not None and send_link(request, user):
            logger.info("web: sent a password reset link to %s", user.get_username())
        return redirect("password-reset-done")
    return render(request, "registration/password_reset_form.html", _context(form=form))


@require_http_methods(["GET"])
def password_reset_done(request: HttpRequest) -> HttpResponse:
    """The same answer whether an account exists or not."""
    return render(request, "registration/password_reset_done.html", _context())


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    """The link of the email: set a new password. Signs out the other sessions of the user."""

    template_name = "registration/password_reset_confirm.html"
    success_url = reverse_lazy("password-reset-complete")
    extra_context = {"version": app_version()}

    def form_valid(self, form: Any) -> HttpResponse:
        response = super().form_valid(form)
        if self.request.session.get(SESSION_KEY) == str(form.user.pk):
            # The login of this browser ended with the new password: start a new session now, before the response
            # saves the old one, which another request of the browser may end meanwhile (SessionInterrupted)
            self.request.session.flush()
        logger.info("web: %s set a new password with a reset link", form.user.get_username())
        return response


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    """The new password is set."""

    template_name = "registration/password_reset_complete.html"
    extra_context = {"version": app_version()}
