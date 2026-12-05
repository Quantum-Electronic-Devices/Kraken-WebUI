"""
Close the WebSocket connections whose session ends (see :mod:`realtime.consumers`): the connection is authenticated
once, when it opens, while the JSON API checks the session with every request.
"""

from typing import Any

from django.db import transaction
from django.http import HttpRequest

from realtime.consumers import check_user_connections


def user_logged_out(
    sender: Any, request: HttpRequest | None, user: Any, **kwargs: Any  # pylint: disable=unused-argument
) -> None:
    """Close the connections of the session that logs out."""
    if user is not None and request is not None:
        check_user_connections(user.pk, session_key=request.session.session_key)


def user_changed(sender: Any, instance: Any, **kwargs: Any) -> None:  # pylint: disable=unused-argument
    """
    Check the sessions of the connections of a changed or deleted user, once the change is committed: a deactivated
    or deleted user or a new password ends the sessions.
    """
    user_pk = instance.pk
    transaction.on_commit(lambda: check_user_connections(user_pk))
