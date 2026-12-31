"""
"Forgot your password?": a link mailed to the address of an account sets a new password.

The pages are shown like the login page. The link uses Django's one-time tokens (:mod:`django.contrib.auth.tokens`):
it is void once the password, the email address or the last sign-in changes, while the account is deactivated, and
after ``settings.PASSWORD_RESET_TIMEOUT`` (30 minutes).

A link is only mailed to an active user whose address is confirmed (see :mod:`service.verification`) and belongs to
no other user, ignoring the case. The page always tells that a link was sent "if an account exists", so it does not
reveal which addresses have an account, and the email is sent in the background, so it takes about as long either
way. A client may ask for :data:`core.ratelimit.PASSWORD_RESETS_PER_IP` links per hour; an address gets at most the
emails of :data:`core.ratelimit.MAILS_PER_ADDRESS`. The page is only offered while the web interface can send emails.
"""

import logging
from typing import Any

from django import forms
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth import views as auth_views
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.decorators.http import require_http_methods

from core.ratelimit import PASSWORD_RESETS_PER_IP
from service import mail, password_change, verification
from service.users import admin_change
from web.forms import SavePasswordForm

logger = logging.getLogger(__name__)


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


class ResetTokenGenerator(PasswordResetTokenGenerator):
    """Django's token, which is also void while the account is deactivated."""

    def _make_hash_value(self, user: Any, timestamp: int) -> str:
        return f"{super()._make_hash_value(user, timestamp)}{user.is_active}"


TOKENS = ResetTokenGenerator()


def send_link(request: HttpRequest, user: Any) -> bool:
    """Mail the link that sets a new password to the user, unless the limit of the address is reached."""
    if not verification.allow_mail(user.email):
        return False
    path = reverse(
        "password-reset-confirm",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "token": TOKENS.make_token(user),
        },
    )
    body = BODY.format(
        name=mail.greeting_name(user),
        username=user.get_username(),
        url=mail.absolute_url(request, path),
    )
    return mail.send(user.email, SUBJECT, body)


@require_http_methods(["GET", "POST"])
def password_reset(request: HttpRequest) -> HttpResponse:
    """Ask for the link that sets a new password, see the module docstring."""
    if not mail.is_configured():
        # Also when an admin removed the email settings while the form was open: no 404 for a form that was shown
        return render(request, "registration/password_reset_unavailable.html", status=503)
    form = PasswordResetRequestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        client = request.META.get("REMOTE_ADDR", "")
        if not PASSWORD_RESETS_PER_IP.hit(client):
            logger.warning("web: too many password reset requests from %s", client)
        elif (user := form.user()) is not None and send_link(request, user):
            logger.info("web: sent a password reset link to %s", user.get_username())
        return redirect("password-reset-done")
    return render(request, "registration/password_reset_form.html", {"form": form})


@require_http_methods(["GET"])
def password_reset_done(request: HttpRequest) -> HttpResponse:
    """The same answer whether an account exists or not."""
    return render(request, "registration/password_reset_done.html")


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    """
    The link of the email: set a new password. Signs out the other sessions of the user. The user need no longer change
    a password an admin set (see :mod:`service.password_change`).
    """

    template_name = "registration/password_reset_confirm.html"
    form_class = SavePasswordForm
    token_generator = TOKENS
    validlink = False
    success_url = reverse_lazy("password-reset-complete")

    def form_valid(self, form: Any) -> HttpResponse:
        with admin_change():
            # Check the token of the link again, with the account as it is stored now
            token = self.request.session[auth_views.INTERNAL_RESET_SESSION_TOKEN]
            stored = get_user_model().objects.filter(pk=form.user.pk).first()
            if not self.token_generator.check_token(stored, token):
                self.validlink = False
                return self.render_to_response(self.get_context_data())
            response = super().form_valid(form)
            password_change.set_must_change_password(form.user, False)  # The user chose this one
        if self.request.session.get(SESSION_KEY) == str(form.user.pk):
            # The login of this browser ended with the new password: start a new session now, before the response
            # saves the old one, which another request of the browser may end meanwhile (SessionInterrupted)
            self.request.session.flush()
        logger.info("web: %s set a new password with a reset link", form.user.get_username())
        return response


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    """The new password is set."""

    template_name = "registration/password_reset_complete.html"
