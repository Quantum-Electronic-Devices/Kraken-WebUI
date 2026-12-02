"""Validation of the values sent by the admin settings page."""

import math
import re
from collections.abc import Callable
from typing import Any

from realtime.hub import validate_topic_filter
from realtime.mqtt import parse_hosts
from service.effective import FIELDS_BY_NAME, is_locked

MONGODB_SCHEMES = ("mongodb://", "mongodb+srv://")
# Characters MongoDB does not allow in database names (on any platform).
INVALID_DATABASE_NAME = re.compile(r'[/\\. "$*<>:|?\x00]')
MAX_TIMEOUT = 60.0
MAX_HISTORY_SIZE = 100_000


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
    return host


def _database_name(value: Any) -> str | None:
    name = _string(value, 63)
    if name is not None and INVALID_DATABASE_NAME.search(name):
        raise ValueError('A database name must not contain spaces or any of /\\."$*<>:|?')
    return name


def _timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Must be a number.")
    if not 0 < value <= MAX_TIMEOUT:
        raise ValueError(f"Must be greater than 0 and at most {MAX_TIMEOUT:g} seconds.")
    return float(value)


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


def _history_size(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Must be an integer.")
    if not 1 <= value <= MAX_HISTORY_SIZE:
        raise ValueError(f"Must be between 1 and {MAX_HISTORY_SIZE}.")
    return value


CLEANERS: dict[str, Callable[[Any], Any]] = {
    "config_db_host": _host,
    "config_db_username": lambda value: _string(value, 255),
    "config_db_password": _secret,
    "config_db_name": _database_name,
    "config_db_timeout": _timeout,
    "mqtt_hosts": _mqtt_hosts,
    "mqtt_username": lambda value: _string(value, 255),
    "mqtt_password": _secret,
    "mqtt_topics": _mqtt_topics,
    "realtime_history_size": _history_size,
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
        If a field is unknown or a value is invalid.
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
    if errors:
        raise InvalidValuesError(errors)
    return cleaned
