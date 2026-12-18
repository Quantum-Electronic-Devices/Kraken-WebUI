"""
A password set by an admin must be changed by the user after signing in.

An admin who sets the password of another user, when creating the user or later on the users page, knows it. The user
must therefore choose a new one: the flag is kept in :class:`service.models.UserProfile`, and while it is set, the user
can only change the password on the profile page. The other pages lead there, and the JSON API and the WebSocket refuse
everything else (see :class:`core.middleware.PasswordChangeMiddleware` and :mod:`realtime.consumers`). The flag is
cleared once the user sets a password of their own: on the profile page or with the link of "Forgot your password?".
An admin who changes their own password chose it, so it is not set then.
"""

from typing import Any

from service.models import UserProfile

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
        "logout",
        "confirm-email",
        "password-reset",
        "password-reset-done",
        "password-reset-confirm",
        "password-reset-complete",
        "health_check",
    }
)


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
