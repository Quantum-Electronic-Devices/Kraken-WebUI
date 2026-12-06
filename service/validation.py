"""
Validation of the values sent by the admin settings page.

Each field validates its own value, see :meth:`service.effective.FieldSpec.clean`. The checks between fields are here.
"""

from typing import Any

from service.effective import FIELDS_BY_NAME, HOST_FIELDS, HostField, is_locked, resolve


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
        given while its (new) host contains credentials, or if a username, password or database name of the sensor
        data database is given while its (new) host URL contains it.

    Notes
    -----
    A host whose password is the mask ``********``, as shown by the settings page, gets the current password back,
    see :func:`service.uri_credentials.UriCredentials.unmask`.
    """
    locked = [name for name in data if name in FIELDS_BY_NAME and is_locked(name)]
    if locked:
        raise LockedFieldsError(locked)
    errors: dict[str, list[str]] = {}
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
    if errors:
        raise InvalidValuesError(errors)
    return cleaned


def _check_replaced(host: HostField, cleaned: dict[str, Any], errors: dict[str, list[str]]) -> None:
    """Reject a setting that the (new) host replaces, e.g. a username while the host contains credentials."""
    current = resolve(host, cleaned)[0]
    for key in host.replaced_parts(current):
        name = host.replaces[key]
        if cleaned.get(name) is not None:
            errors[name] = [
                f"Taken from the host URL. Remove the {host.part_label(key)} from the host URL to set it here."
            ]
