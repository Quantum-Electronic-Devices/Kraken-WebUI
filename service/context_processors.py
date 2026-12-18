"""Template context processors of the service app."""

from typing import Any

from django.http import HttpRequest

from service.password_change import session_requires_change
from service.roles import role_of


def user_role(request: HttpRequest) -> dict[str, Any]:
    """
    Expose the role of the logged-in user as ``user_role``, e.g. to show the admin navigation to admins only.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"user_role": "viewer" | "editor" | "admin"}`` or ``{"user_role": None}`` for anonymous users.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"user_role": None}
    return {"user_role": role_of(user)}


def password_change(request: HttpRequest) -> dict[str, Any]:
    """
    Expose whether the signed-in user must change the password an admin set as ``password_change_required``, read from
    the session (see :mod:`service.password_change`). The site header then leaves out the states of the services.

    Parameters
    ----------
    request: HttpRequest
        The request.

    Returns
    -------
    dict
        ``{"password_change_required": bool}``.
    """
    session = getattr(request, "session", None)
    return {"password_change_required": session is not None and session_requires_change(session)}
