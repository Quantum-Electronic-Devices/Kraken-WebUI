"""
Validation of the values sent by the admin settings page.

Each field validates its own value, see :meth:`service.effective.FieldSpec.clean`. The checks between fields are here.
"""

import logging
from typing import Any

from django.utils.crypto import constant_time_compare

from core.ratelimit import SERVER_PASSWORD_ATTEMPTS
from core.sorting import natural_sorted
from service.effective import FIELDS_BY_NAME, HOST_FIELDS, PASSWORD_DESTINATIONS, HostField, is_locked, resolve

logger = logging.getLogger(__name__)

# The key of the passwords entered to use another server, {password field: password}, see :func:`clean_values`.
CONFIRM_PASSWORDS = "confirm_passwords"

# The errors of a password that is not entered again, or not correctly, for another server, see :func:`clean_values`.
PASSWORD_AGAIN = "Enter the password again to use another host."
PASSWORD_WRONG = "The password is not correct."
PASSWORD_LIMITED = "Too many attempts to enter the password. Try again later."
ENVIRONMENT_PASSWORD_AGAIN = "Enter the password set in {env_var} to use another host."
ENVIRONMENT_PASSWORD_WRONG = "The password does not match the one set in {env_var}."
ENVIRONMENT_PASSWORD_LIMITED = "Too many attempts to enter the password set in {env_var}. Try again later."


class SettingsError(Exception):
    """The base class of the errors of :func:`clean_values`."""


class LockedFieldsError(SettingsError):
    """
    Settings that are given in the environment cannot be changed.

    Parameters
    ----------
    fields: list of str
        The locked settings.
    """

    def __init__(self, fields: list[str]) -> None:
        super().__init__(
            "These settings are set by environment variables and cannot be changed here: " + ", ".join(fields) + "."
        )
        self.fields = fields


class InvalidValuesError(SettingsError):
    """
    Some values are invalid.

    Parameters
    ----------
    errors: dict
        The error messages per field.
    """

    def __init__(self, errors: dict[str, list[str]]) -> None:
        super().__init__("Some settings are invalid.")
        self.errors = errors


def clean_values(data: dict[str, Any]) -> dict[str, Any]:
    """
    Validate and normalize the values sent by the settings page.

    Parameters
    ----------
    data: dict
        Field names and values. ``null`` (or an empty string) clears a setting, i.e. the default is used again.

    Returns
    -------
    dict
        The values as stored in :class:`service.models.ServiceSettings`.

    Raises
    ------
    LockedFieldsError
        If a field is given in the environment. Checked first.
    InvalidValuesError
        If a field is unknown or a value is invalid, if a username or password of the configuration database is
        given while its (new) host contains credentials, if a username, password or database name of the sensor
        data database is given while its (new) host URL contains it, if `confirm_passwords` is invalid, or if the
        server of a password changes without the password, see :func:`_check_password_destination`.

    Notes
    -----
    A host whose password is the mask ``********``, as shown by the settings page, gets the current password back,
    see :func:`service.uri_credentials.UriCredentials.unmask`.

    If a setting naming the server of a password changes, the current password (stored on the page or set in the
    environment) has to be sent in ``confirm_passwords`` (:data:`CONFIRM_PASSWORDS`), ``{"<password field>":
    "<password>"}``: it confirms the change of the server. It is compared with the current password and not returned,
    so the current password stays as it is and is used for the new server. A new password sent as the value of the
    password field is stored instead, without a confirmation.
    """
    data = dict(data)
    confirmations = data.pop(CONFIRM_PASSWORDS, None)
    locked = [name for name in data if name in FIELDS_BY_NAME and is_locked(name)]
    if locked:
        raise LockedFieldsError(locked)
    errors: dict[str, list[str]] = {}
    confirmations = _confirmations(confirmations, errors)
    cleaned: dict[str, Any] = {}
    for name, raw in data.items():
        if name not in FIELDS_BY_NAME:
            errors[name] = ["Unknown setting."]
        elif raw is None:
            cleaned[name] = None
        else:
            try:
                cleaned[name] = FIELDS_BY_NAME[name].clean(raw)
            except ValueError as exc:
                errors[name] = [str(exc)]
    for host in HOST_FIELDS:
        if host.name not in errors:
            _check_replaced(host, cleaned, errors)
    if not errors:
        for password, destinations in PASSWORD_DESTINATIONS.items():
            _check_password_destination(password, destinations, cleaned, confirmations.get(password), errors)
    if errors:
        raise InvalidValuesError(errors)
    return cleaned


def _confirmations(value: Any, errors: dict[str, list[str]]) -> dict[str, Any]:
    """Return the passwords entered to use another server (``confirm_passwords``), or add the error if invalid."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors[CONFIRM_PASSWORDS] = ["Must be an object."]
        return {}
    if unknown := natural_sorted(name for name in value if name not in PASSWORD_DESTINATIONS):
        errors[CONFIRM_PASSWORDS] = [f"Unknown password: {', '.join(unknown)}."]
    return value


def _check_replaced(host: HostField, cleaned: dict[str, Any], errors: dict[str, list[str]]) -> None:
    """Reject a setting that the (new) host replaces, e.g. a username while the host contains credentials."""
    current = resolve(host, cleaned)[0]
    for key in host.replaced_parts(current):
        name = host.replaces[key]
        if cleaned.get(name) is not None:
            errors[name] = [
                f"Taken from the host URL. Remove the {host.part_label(key)} from the host URL to set it here."
            ]


def _moves(destinations: tuple[str, ...], cleaned: dict[str, Any]) -> bool:
    """
    Return True if the new values change the server the password is sent to. A password that the new host URL
    replaces is not sent, so its server does not count.
    """
    if not any(
        resolve(FIELDS_BY_NAME[name], cleaned)[0] != resolve(FIELDS_BY_NAME[name])[0]
        for name in destinations
        if name in cleaned
    ):
        return False
    return not any(
        host.name in destinations and "password" in host.replaced_parts(resolve(host, cleaned)[0])
        for host in HOST_FIELDS
    )


def _check_password_destination(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    password: str,
    destinations: tuple[str, ...],
    cleaned: dict[str, Any],
    confirmation: Any,
    errors: dict[str, list[str]],
) -> None:
    """
    A password is never sent to another server than the one it was stored for (`destinations` name it, see
    :data:`service.effective.PASSWORD_DESTINATIONS`) unless it is entered as `confirmation` and matches the current one
    (stored on the page or set in the environment). A new password stored with the change needs none. The attempts are
    limited (:data:`core.ratelimit.SERVER_PASSWORD_ATTEMPTS`), so that the password cannot be guessed.
    """
    spec = FIELDS_BY_NAME[password]
    current, source = resolve(spec)
    if not current or not _moves(destinations, cleaned):
        return
    if source not in ("ui", "environment") or password in cleaned:
        return  # A default of the settings file, which the page does not manage, or a new (or cleared) password
    environment = source == "environment"
    name = spec.env_var if environment else password
    if confirmation is None or confirmation == "":
        errors[password] = [ENVIRONMENT_PASSWORD_AGAIN.format(env_var=spec.env_var) if environment else PASSWORD_AGAIN]
    elif not SERVER_PASSWORD_ATTEMPTS.hit(password):
        logger.warning("service: too many attempts to confirm the password of %s for another host", name)
        errors[password] = [
            ENVIRONMENT_PASSWORD_LIMITED.format(env_var=spec.env_var) if environment else PASSWORD_LIMITED
        ]
    elif not isinstance(confirmation, str) or not constant_time_compare(confirmation, current):
        logger.warning("service: wrong password of %s entered to use another host", name)
        errors[password] = [ENVIRONMENT_PASSWORD_WRONG.format(env_var=spec.env_var) if environment else PASSWORD_WRONG]
