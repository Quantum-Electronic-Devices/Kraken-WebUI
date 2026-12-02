"""
The roles of the web interface, mapped onto the flags of the Django user.

* ``viewer``: any active user. May view everything.
* ``editor``: ``is_staff``. May additionally change the sensor configuration.
* ``admin``: ``is_superuser`` (and ``is_staff``). May additionally use the admin settings.
"""

from typing import Any, Literal

Role = Literal["viewer", "editor", "admin"]
ROLES: tuple[Role, ...] = ("viewer", "editor", "admin")


def role_of(user: Any) -> Role:
    """
    Return the role of a user.

    Parameters
    ----------
    user: User or AnonymousUser
        The user.

    Returns
    -------
    str
        ``"admin"`` for superusers, ``"editor"`` for staff users and ``"viewer"`` otherwise.
    """
    if user.is_superuser:
        return "admin"
    if user.is_staff:
        return "editor"
    return "viewer"


def set_role(user: Any, role: str) -> None:
    """
    Set the flags of a user according to a role. The user is not saved.

    Parameters
    ----------
    user: User
        The user.
    role: str
        One of :data:`ROLES`. An admin is always staff, too.

    Raises
    ------
    ValueError
        If the role is unknown.
    """
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}. Valid roles: {', '.join(ROLES)}.")
    user.is_superuser = role == "admin"
    user.is_staff = role in ("editor", "admin")
