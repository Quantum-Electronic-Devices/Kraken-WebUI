"""User management of the admin settings: serialization, validation and the guard rails that keep an admin."""

import hashlib
import json
import threading
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.ratelimit import PASSWORD_CHECKS_PER_USER
from core.sorting import natural_sorted
from service.effective import change_of
from service.models import SINGLETON_PK, AccountsChange, UserProfile
from service.password_change import must_change_password
from service.roles import ROLES, role_of
from service.verification import is_verified

USER_FIELDS = ("username", "password", "role", "first_name", "last_name", "email", "is_active")
CREATE_FIELDS = frozenset(USER_FIELDS)
UPDATE_FIELDS = frozenset(USER_FIELDS)
# The fields of a user that the revision covers, see :func:`user_revision`
REVISION_FIELDS = ("role", "username", "is_active", "first_name", "last_name", "email")


def user_revision(user: AbstractUser) -> str:
    """
    Return the revision of a user: a hash of the fields an admin changes on the users page (role, username, active
    flag, name and email address). A change based on another revision (``If-Match``, see
    :func:`service.views.user_detail`) is refused, so that two admins changing the same user at the same time do not
    overwrite each other unnoticed.

    The sign-in times, the password and the confirmation of the email address are not covered: they do not conflict
    with the changes of an admin.

    Parameters
    ----------
    user: User
        The user.

    Returns
    -------
    str
        The revision, 20 hexadecimal digits.
    """
    values = [role_of(user), *(getattr(user, name) for name in REVISION_FIELDS[1:])]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()[:20]


def user_dict(user: AbstractUser) -> dict[str, Any]:
    """
    Serialize a user. The password hash is never returned.

    Parameters
    ----------
    user: User
        The user.

    Returns
    -------
    dict
        The keys ``id`` (the UUID of the user as a string), ``username`` (the name to sign in with, shown as the
        label of the user), ``first_name``, ``last_name``, ``email``, ``email_verified`` (whether the user confirmed
        the address, see :mod:`service.verification`), ``must_change_password`` (whether the user must still change
        the password an admin set, see :mod:`service.password_change`), ``role``, ``is_active``, ``last_login`` and
        ``date_joined`` (ISO 8601 or None), ``revision`` (see :func:`user_revision`), and ``role_changed_at`` (ISO
        8601) and ``role_changed_by`` (the username), when and by whom the role was last changed (see
        :func:`record_role_change`), None if unknown.
    """
    role_change = _role_change(user)
    return {
        "id": str(user.pk),
        "username": user.get_username(),
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "email_verified": is_verified(user),
        "must_change_password": must_change_password(user),
        "role": role_of(user),
        "is_active": user.is_active,
        "last_login": user.last_login.isoformat() if user.last_login else None,
        "date_joined": user.date_joined.isoformat(),
        "revision": user_revision(user),
        "role_changed_at": role_change.role_changed_at.isoformat() if role_change.role_changed_at else None,
        "role_changed_by": role_change.role_changed_by.get_username() if role_change.role_changed_by else None,
    }


def user_dicts() -> list[dict[str, Any]]:
    """
    Serialize all users, see :func:`user_dict`.

    Returns
    -------
    list of dict
        The users in the natural order of their usernames ("user2" before "User10"), see
        :func:`core.sorting.natural_sorted`.
    """
    users = get_user_model().objects.select_related("kraken_profile__role_changed_by")
    return [user_dict(user) for user in natural_sorted(users, key=lambda user: user.get_username())]


def _role_change(user: Any) -> UserProfile:
    """The profile of `user` that holds the last change of the role; an empty one if the user has no profile."""
    try:
        return user.kraken_profile
    except UserProfile.DoesNotExist:
        return UserProfile()


def record_role_change(user: Any, by: Any) -> None:
    """
    Record that the role of a user was changed now, see :class:`service.models.UserProfile`. The users page tells who
    changed a role meanwhile with it, also if several changes of the users arrive together. Call it in the transaction
    of the change.

    Parameters
    ----------
    user: User
        The user whose role was changed.
    by: User
        The admin who changed it.
    """
    defaults = {"role_changed_at": timezone.now(), "role_changed_by": by}
    user.kraken_profile, _ = UserProfile.objects.update_or_create(user=user, defaults=defaults)


# The error of a name with a line break or another control character, see :func:`has_control_characters`
NAME_CONTROL_CHARACTERS = "Names cannot contain line breaks or control characters."
# The error of an email address with a control character, see :func:`has_control_characters`
EMAIL_CONTROL_CHARACTERS = "Email addresses cannot contain control characters."
# Characters that change the direction of the text that follows them (embeddings, overrides and isolates). They can
# make a name look different from what it is, e.g. in the greeting of an email.
BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def has_control_characters(value: str) -> bool:
    """
    Tell whether a text contains a control character (Unicode category Cc, e.g. a line break or a tab), a line or
    paragraph separator (Zl, Zp) or a character that changes the direction of the text (see ``BIDI_CONTROLS``).

    The other invisible formatting characters (Cf) are allowed: the zero-width (non-)joiner belongs to the spelling of
    names in some scripts, e.g. Persian, and to emoji.

    Parameters
    ----------
    value: str
        The text.

    Returns
    -------
    bool
        True if the text contains such a character.
    """
    return any(char in BIDI_CONTROLS or unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in value)


def _name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("Must be a string.")
    # Surrounding whitespace, e.g. a line break pasted with the name, is removed like before
    value = value.strip()
    if len(value) > 150:
        raise ValidationError("At most 150 characters are allowed.")
    if has_control_characters(value):
        raise ValidationError(NAME_CONTROL_CHARACTERS)
    return value


def _username(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("A username is required.")
    # Read like the login form reads the input (NFKC, e.g. full-width letters), as Django's create_user() does: a
    # username in another spelling could not be used to sign in, and would look like the account it is a spelling of
    value = get_user_model().normalize_username(value.strip())
    if len(value) > 150:
        raise ValidationError("At most 150 characters are allowed.")
    get_user_model().username_validator(value)
    return value


def username_in_use(username: str, exclude: AbstractUser | None = None) -> str | None:
    """
    Check that no other user has a username. Usernames are case-sensitive, like the sign-in (see
    :mod:`service.backends`); other spellings are normalized by the cleaning of the username before.

    Parameters
    ----------
    username: str
        The cleaned username.
    exclude: User or None, default=None
        The user being changed, who may keep their own username.

    Returns
    -------
    str or None
        The error message if another user has this username, else None.
    """
    users = get_user_model().objects.filter(username=username)
    if exclude is not None:
        users = users.exclude(pk=exclude.pk)
    return f"A user named {username!r} already exists." if users.exists() else None


def _email(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("Must be a string.")
    value = value.strip()
    if value:
        validate_email(value)
        # A quoted local part may hold control characters, e.g. the escape character that starts a terminal sequence
        # ("\x1b[2J"@example.com), and the domain a character that changes the direction of the text. Nobody has such
        # an address, but it is shown on the users page and written to the log.
        if has_control_characters(value):
            raise ValidationError(EMAIL_CONTROL_CHARACTERS)
    return value


def email_in_use(email: str, exclude: AbstractUser | None = None) -> str | None:
    """
    Check that no other user has an email address, ignoring the case. Users can sign in with their email address
    (see :mod:`service.backends`), which only works if it identifies a single user.

    Parameters
    ----------
    email: str
        The cleaned email address. An empty address is never in use.
    exclude: User or None, default=None
        The user being changed, who may keep their own address.

    Returns
    -------
    str or None
        The error message if another user has this email address, else None.
    """
    if not email:
        return None
    users = get_user_model().objects.filter(email__iexact=email)
    if exclude is not None:
        users = users.exclude(pk=exclude.pk)
    owner = users.order_by("username").first()
    if owner is None:
        return None
    return f"The email address is already used by {owner.get_username()!r}."


def _password(value: Any) -> str:
    # The strength is checked by the password validators of Django once the user is known.
    if not isinstance(value, str) or not value:
        raise ValidationError("A password is required.")
    return value


def _role(value: Any) -> str:
    if value not in ROLES:
        raise ValidationError(f"Must be one of {', '.join(ROLES)}.")
    return str(value)


def _is_active(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValidationError("Must be true or false.")
    return value


CLEANERS = {
    "username": _username,
    "password": _password,
    "role": _role,
    "first_name": _name,
    "last_name": _name,
    "email": _email,
    "is_active": _is_active,
}


def clean_user_data(data: dict[str, Any], allowed: frozenset[str]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """
    Validate the fields of a user sent by the users page, for a new user and for a change alike. Surrounding whitespace
    is removed; a username is also normalized like the login form reads it (NFKC), see :func:`username_in_use`.

    Parameters
    ----------
    data: dict
        The fields.
    allowed: frozenset of str
        The fields that may be given, :data:`CREATE_FIELDS` or :data:`UPDATE_FIELDS`.

    Returns
    -------
    tuple of dict
        The cleaned values and the error messages per field.
    """
    cleaned: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    for name, value in data.items():
        if name not in allowed:
            errors[name] = ["Unknown or read-only field."]
            continue
        try:
            cleaned[name] = CLEANERS[name](value)
        except ValidationError as exc:
            errors[name] = list(exc.messages)
    return cleaned, errors


def guard_admin_change(
    actor: Any, target: AbstractUser, *, role: str | None = None, is_active: bool | None = None, delete: bool = False
) -> str | None:
    """
    Check the guard rails that keep the web interface manageable.

    An admin cannot deactivate or delete their own account, and the last active admin can never be demoted,
    deactivated or deleted. An admin may demote their own account while another active admin is left; the caller
    then asks for the password (:func:`check_current_password`), see :func:`service.views.user_detail`.

    Parameters
    ----------
    actor: User
        The admin making the change.
    target: User
        The user being changed.
    role: str or None, default=None
        The new role, None if unchanged.
    is_active: bool or None, default=None
        The new active flag, None if unchanged.
    delete: bool, default=False
        True if the user is deleted.

    Returns
    -------
    str or None
        The reason why the change is refused, or None if it is allowed.
    """
    demote = role is not None and role != "admin"
    deactivate = is_active is False
    if not (demote or deactivate or delete):
        return None
    action = "delete" if delete else "deactivate" if deactivate else "demote"
    if target.pk == actor.pk and action != "demote":
        return f"You cannot {action} your own account."
    if (
        target.is_superuser
        and target.is_active
        and not get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(pk=target.pk).exists()
    ):
        return f"Cannot {action} {target.get_username()!r}: it is the last active administrator."
    return None


# The errors of the current password, checked before sensitive changes: a new email address on the profile
# (web.forms.ProfileForm) and an admin demoting their own account (service.views.user_detail)
PASSWORD_INCORRECT = "The password is not correct."
PASSWORD_TRIES_EXCEEDED = "Too many password attempts. Try again later."


@sensitive_variables("password")
def check_current_password(user: AbstractUser, password: Any, required: str) -> str | None:
    """
    Check the current password of a user before a sensitive change. Each check counts against
    ``PASSWORD_CHECKS_PER_USER`` (see :mod:`core.ratelimit`), the correct ones too, so that the checks cannot be used
    to guess the password.

    Parameters
    ----------
    user: User
        The user whose password is checked.
    password: Any
        The password sent, None or an empty string if none was given.
    required: str
        The error if no password was given; nothing is counted then.

    Returns
    -------
    str or None
        The error message, or None if the password is correct.
    """
    if not isinstance(password, str) or not password:
        return required
    if not PASSWORD_CHECKS_PER_USER.hit(str(user.pk)):
        return PASSWORD_TRIES_EXCEEDED
    if not user.check_password(password):
        return PASSWORD_INCORRECT
    return None


# Serializes the changes of users that can remove an administrator in this process, see :func:`admin_change`
_ADMIN_CHANGES = threading.Lock()


@contextmanager
def admin_change() -> Iterator[None]:
    """
    Run a change of a user that can remove an administrator (demote, deactivate or delete) one at a time: the check of
    :func:`guard_admin_change` and the write must be atomic. Otherwise two admins demoting each other at the same time
    would both pass the check, and no admin would be left.

    The changes wait for each other in a queue: a lock of the process, and in the transaction the rows of the active
    admins are locked (``SELECT ... FOR UPDATE``), so that other processes wait as well. SQLite has no row locks, but it
    writes one transaction at a time.

    Read the user being changed inside the block, so that the check sees the result of the changes before.
    """
    with _ADMIN_CHANGES, transaction.atomic():
        admins = get_user_model().objects.select_for_update().filter(is_superuser=True, is_active=True)
        list(admins.values_list("pk", flat=True))
        yield


def record_change(by: Any) -> None:
    """
    Record that the user accounts were changed now, see :class:`service.models.AccountsChange`. Call it in the
    transaction of the change, so that the admins get the list of users with the change (realtime.signals).

    Parameters
    ----------
    by: User
        The user who made the change.
    """
    AccountsChange(updated_at=timezone.now(), updated_by=by).save()


def last_change() -> dict[str, Any]:
    """
    Return when and by whom the user accounts were last changed.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``, the time in ISO 8601 format. The user is None if
        unknown, e.g. deleted since.
    """
    return change_of(AccountsChange.objects.select_related("updated_by").filter(pk=SINGLETON_PK).first())
