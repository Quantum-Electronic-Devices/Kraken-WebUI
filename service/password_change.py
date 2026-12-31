"""
A password set by an admin must be changed by the user after signing in.

An admin who sets the password of another user, when creating the user or later on the users page, knows it. The user
must therefore choose a new one: the flag is kept in :class:`service.models.UserProfile`, and while it is set, the user
can only change the password on the profile page. The other pages lead there, and the JSON API and the WebSocket refuse
everything else (see :class:`core.middleware.PasswordChangeMiddleware` and :mod:`realtime.consumers`). The flag is
cleared once the user sets a password of their own: on the profile page or with the link of "Forgot your password?".
An admin who changes their own password chose it, so it is not set then.

The checks of every request read the flag from the session (``SESSION_FLAG``), not from the database: it is copied
there when the user signs in (:func:`remember_in_session`) and removed when the user changes the password on the
profile page. This is only correct because setting a new password ENDS ALL SESSIONS of the user (Django's session
hash, see ``django.contrib.auth.get_user``): a session from before the admin set the password cannot go on without the
flag, the user must sign in again, and the flag is copied then. That the sessions end is required for security in any
case: an admin hands out a new password when an account may be compromised, and whoever took it over must lose access
at once. web.tests.test_password_change.AdminPasswordEndsSessionsTests guards it and must stay.
"""

from typing import Any

from django.contrib.auth import get_user_model
from django.utils.crypto import constant_time_compare, salted_hmac

from service.models import UserProfile

# The key of the flag in the session, see the module docstring
SESSION_FLAG = "kraken_must_change_password"

# The error of the JSON API and the WebSocket while the password must be changed
MUST_CHANGE_PASSWORD = "You must change your password first."

# The views a user who must change the password can still use: the profile page and the API it uses, signing in and
# out, the links mailed to the user and the health check. The static files are served before the views.
ALLOWED_VIEWS = frozenset(
    {
        "profile",
        "profile-api",
        "profile-confirmation",
        "login",
        "login-params",
        "logout",
        "confirm-email",
        "password-reset",
        "password-reset-done",
        "password-reset-confirm",
        "password-reset-complete",
        "health_check",
    }
)


def password_nonce(user: Any) -> str:
    """
    The nonce a user sends with a new password on the profile page: a keyed hash of the stored password and of whether
    the account is active, so it is void once one of them changes. Add other properties of the account here if a change
    of them must refuse a new password, too. The link of "Forgot your password?" has Django's token instead, which is
    built from the stored password and the active flag in the same way (:mod:`web.password_reset`).
    """
    account = f"{user.pk}|{user.password}|{user.is_active}"
    return salted_hmac("service.password_change.nonce", account, algorithm="sha256").hexdigest()


def nonce_is_valid(user: Any, nonce: str) -> bool:
    """
    Whether `nonce` is the one of the account as it is stored now. Call it inside :func:`service.users.admin_change`:
    otherwise whoever took an account over could replace the password an admin hands out at the same moment.
    """
    stored = get_user_model().objects.filter(pk=user.pk).first()
    return stored is not None and constant_time_compare(nonce, password_nonce(stored))


def must_change_password(user: Any) -> bool:
    """
    Return whether the user must change the password before using the web interface. Users without a profile need
    not. Use ``select_related("kraken_profile")`` to read many users.
    """
    try:
        return bool(user.kraken_profile.must_change_password)
    except UserProfile.DoesNotExist:
        return False


def set_must_change_password(user: Any, required: bool) -> None:
    """Store whether the user must change the password. Clearing it writes nothing if it is not set."""
    if required or must_change_password(user):
        user.kraken_profile, _ = UserProfile.objects.update_or_create(
            user=user, defaults={"must_change_password": required}
        )


def remember_in_session(request: Any, user: Any) -> None:
    """Copy the flag of ``user`` into the session of ``request`` when the user signs in, see the module docstring."""
    if must_change_password(user):
        request.session[SESSION_FLAG] = True
    else:
        request.session.pop(SESSION_FLAG, None)


def session_requires_change(session: Any) -> bool:
    """Return whether the session belongs to a user who must change the password, without reading the database."""
    return bool(session.get(SESSION_FLAG))
