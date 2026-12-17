"""
Close the WebSocket connections (see :mod:`realtime.consumers`) and end the Server-Sent Events streams (see
:mod:`realtime.sessions`) whose session ends: they are authenticated once, when they open, while the JSON API checks
the session with every request.
"""

from typing import Any

from django.db import transaction
from django.http import HttpRequest

from realtime.consumers import check_user_connections, user_profile_changed, users_changed
from realtime.sessions import check_user_streams


def user_logged_out(
    sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any  # pylint: disable=unused-argument
) -> None:
    """Close the connections and end the streams of the session that logs out."""
    if user is not None and request is not None:
        check_user_connections(user.pk, session_key=request.session.session_key)
        check_user_streams(user.pk, session_key=request.session.session_key)


def user_changed(sender: Any, instance: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """
    Check the sessions of the connections and streams of a changed or deleted user, once the change is committed: a
    deactivated or deleted user or a new password ends the sessions. The connections that are kept get the new profile,
    and the admins the new list of users, e.g. also after a sign-in (the time of the last sign-in).
    """
    user_pk = instance.pk

    def changed() -> None:
        check_user_connections(user_pk)
        check_user_streams(user_pk)
        user_profile_changed(user_pk)
        users_changed()

    transaction.on_commit(changed)


def email_verification_changed(sender: Any, instance: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """
    Send the profile of a user whose email address was confirmed (or not) to the connections of the user, and the
    users to the admins.
    """
    user_pk = instance.pk

    def changed() -> None:
        user_profile_changed(user_pk)
        users_changed()  # The users page shows whether the address is confirmed

    transaction.on_commit(changed)
