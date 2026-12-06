"""Validation of the values sent by the admin settings page."""

import math
import re
from collections.abc import Callable
from typing import Any

from realtime.hub import validate_topic_filter
from realtime.mqtt import parse_hosts
from service import effective, mongo_uri, postgres
from service.effective import (
    CREDENTIAL_FIELDS,
    DATA_HOST_FIELD,
    DATA_URL_FIELDS,
    FIELDS_BY_NAME,
    HOST_FIELD,
    PART_LABELS,
    FieldSpec,
    is_locked,
)

MONGODB_SCHEMES = mongo_uri.SCHEMES
# Characters MongoDB does not allow in database names (on any platform).
INVALID_DATABASE_NAME = re.compile(r'[/\\. "$*<>:|?\x00]')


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


def _string(value: Any, max_length: int) -> str | None:
    if not isinstance(value, str):
        raise ValueError("Must be a string or null.")
    value = value.strip()
    if len(value) > max_length:
        raise ValueError(f"At most {max_length} characters are allowed.")
    return value or None


def _secret(value: Any) -> str | None:
    # Secrets are not stripped: leading or trailing spaces may be part of a password.
    if not isinstance(value, str):
        raise ValueError("Must be a string or null.")
    if len(value) > 255:
        raise ValueError("At most 255 characters are allowed.")
    return value or None


def _host(value: Any) -> str | None:
    host = _string(value, 2048)
    if host is not None and not host.startswith(MONGODB_SCHEMES):
        raise ValueError("Must be a MongoDB connection string starting with mongodb:// or mongodb+srv://.")
    if host is not None:
        host = mongo_uri.encode_credentials(host)
        if mongo_uri.is_masked(host):
            host = mongo_uri.unmask(host, effective.value(HOST_FIELD))
    return host


def _postgres_host(value: Any) -> str | None:
    host = _string(value, 2048)
    if host is not None:
        host = postgres.encode_credentials(host)  # Only changes a URL
        if postgres.is_masked(host):
            host = postgres.unmask(host, effective.value(DATA_HOST_FIELD))
        postgres.parse_host(host)
    return host


def _database_name(value: Any) -> str | None:
    name = _string(value, 63)
    if name is not None and INVALID_DATABASE_NAME.search(name):
        raise ValueError('A database name must not contain spaces or any of /\\."$*<>:|?')
    return name


def _check_bounds(spec: FieldSpec, value: float) -> None:
    assert spec.min_value is not None and spec.max_value is not None
    if not spec.min_value <= value <= spec.max_value:
        raise ValueError(f"Must be between {spec.min_value:g} and {spec.max_value:g}.")


def _number(spec: FieldSpec) -> Callable[[Any], float]:
    """Return the cleaner of a number between the bounds of the field."""

    def clean(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("Must be a number.")
        _check_bounds(spec, value)
        return float(value)

    return clean


def _integer(spec: FieldSpec) -> Callable[[Any], int]:
    """Return the cleaner of an integer between the bounds of the field."""

    def clean(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Must be an integer.")
        _check_bounds(spec, value)
        return value

    return clean


def _choice(spec: FieldSpec) -> Callable[[Any], str | None]:
    """Return the cleaner of one of the choices of the field. The case is ignored, an empty string clears it."""
    assert spec.choices is not None
    choices = spec.choices

    def clean(value: Any) -> str | None:
        if not isinstance(value, str):
            raise ValueError("Must be a string or null.")
        choice = value.strip().upper()
        if not choice:
            return None
        if choice not in choices:
            raise ValueError(f"Must be one of {', '.join(choices)}.")
        return choice

    return clean


def _mqtt_hosts(value: Any) -> str | None:
    hosts = _string(value, 2048)
    if hosts is not None:
        parse_hosts(hosts)
        hosts = ",".join(host.strip() for host in hosts.split(","))
    return hosts


def _mqtt_topics(value: Any) -> str | None:
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise ValueError("Must be a comma-separated string or a list of strings.")
        value = ",".join(value)
    topics_string = _string(value, 4096)
    if topics_string is None:
        return None
    topics = [topic.strip() for topic in topics_string.split(",") if topic.strip()]
    if not topics:
        raise ValueError("At least one topic is required.")
    for topic in topics:
        validate_topic_filter(topic)
    return ",".join(topics)


CLEANERS: dict[str, Callable[[Any], Any]] = {
    "config_db_host": _host,
    "config_db_username": lambda value: _string(value, 255),
    "config_db_password": _secret,
    "config_db_name": _database_name,
    "config_db_timeout": _number(FIELDS_BY_NAME["config_db_timeout"]),
    "data_db_host": _postgres_host,
    "data_db_username": lambda value: _string(value, 255),
    "data_db_password": _secret,
    "data_db_name": lambda value: _string(value, 63),
    "data_db_timeout": _number(FIELDS_BY_NAME["data_db_timeout"]),
    "mqtt_hosts": _mqtt_hosts,
    "mqtt_username": lambda value: _string(value, 255),
    "mqtt_password": _secret,
    "mqtt_topics": _mqtt_topics,
    "realtime_history_size": _integer(FIELDS_BY_NAME["realtime_history_size"]),
    "session_days": _integer(FIELDS_BY_NAME["session_days"]),
    "log_level": _choice(FIELDS_BY_NAME["log_level"]),
}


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
                cleaned[name] = CLEANERS[name](raw)
            except ValueError as exc:
                errors[name] = [str(exc)]
    if HOST_FIELD not in errors:
        _check_host_credentials(cleaned, errors)
    if DATA_HOST_FIELD not in errors:
        _check_data_host_parts(cleaned, errors)
    if errors:
        raise InvalidValuesError(errors)
    return cleaned


def _check_host_credentials(cleaned: dict[str, Any], errors: dict[str, list[str]]) -> None:
    """Reject a username or password if the (new) host of the configuration database contains credentials."""
    given = [name for name in CREDENTIAL_FIELDS if cleaned.get(name) is not None]
    if given and mongo_uri.credentials(effective.resolve(FIELDS_BY_NAME[HOST_FIELD], cleaned)[0]) is not None:
        for name in given:
            errors[name] = ["Taken from the host URL. Remove the credentials from the host URL to set it here."]


def _check_data_host_parts(cleaned: dict[str, Any], errors: dict[str, list[str]]) -> None:
    """Reject a username, password or database name if the (new) URL of the sensor data database contains it."""
    parts = postgres.url_parts(effective.resolve(FIELDS_BY_NAME[DATA_HOST_FIELD], cleaned)[0])
    for key, name in DATA_URL_FIELDS.items():
        if key in parts and cleaned.get(name) is not None:
            errors[name] = [f"Taken from the host URL. Remove the {PART_LABELS[key]} from the host URL to set it here."]
