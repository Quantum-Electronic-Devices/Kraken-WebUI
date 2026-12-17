"""
The settings that can be overridden on the admin settings page: their groups and the kinds of fields, which parse,
convert, describe and validate a value. The settings themselves are listed in :data:`service.effective.FIELDS`.
"""

import math
import re
from dataclasses import dataclass
from email.utils import formataddr, parseaddr
from typing import Any, ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from config.env import optional_text, text
from realtime.hosts import format_server, parse_hosts, parse_server
from realtime.topics import validate_topic_filter

GROUP_CONFIG_DB = "config_db"
GROUP_DATA_DB = "data_db"
GROUP_MQTT = "mqtt"
GROUP_WEB = "web"
GROUP_EMAIL = "email"
GROUPS = (GROUP_CONFIG_DB, GROUP_DATA_DB, GROUP_MQTT, GROUP_EMAIL, GROUP_WEB)
# The groups whose connection can be tested on the settings page.
CONNECTION_GROUPS = (GROUP_CONFIG_DB, GROUP_DATA_DB, GROUP_MQTT, GROUP_EMAIL)
GROUP_LABELS = {
    GROUP_CONFIG_DB: "Configuration database",
    GROUP_DATA_DB: "Sensor data database",
    GROUP_MQTT: "MQTT broker",
    GROUP_WEB: "Web interface",
    GROUP_EMAIL: "Email (SMTP)",
}
# The settings dict of each group, the environment/default layer.
GROUP_SETTINGS = {
    GROUP_CONFIG_DB: "KRAKEN_CONFIG_DATABASE",
    GROUP_DATA_DB: "KRAKEN_DATA_DATABASE",
    GROUP_MQTT: "KRAKEN_MQTT",
    GROUP_WEB: "KRAKEN_WEB",
    GROUP_EMAIL: "KRAKEN_EMAIL",
}

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
# How the connection to the SMTP server is encrypted: not at all, upgraded with STARTTLS, or TLS from the start
EMAIL_SECURITY = ("NONE", "STARTTLS", "SSL")


def _split_list(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _join_list(items: Any) -> Any:
    return ",".join(items) if isinstance(items, list) else items


def _string(raw: Any, max_length: int) -> str | None:
    """Return the stripped string, None if it is empty."""
    if not isinstance(raw, str):
        raise ValueError("Must be a string or null.")
    raw = raw.strip()
    if len(raw) > max_length:
        raise ValueError(f"At most {max_length} characters are allowed.")
    return raw or None


@dataclass(frozen=True, kw_only=True)
class FieldSpec:  # pylint: disable=too-many-instance-attributes
    """
    A setting that can be overridden on the admin settings page: a text, the base class of all settings.

    The subclasses change how the value is parsed from the environment (:meth:`from_env`), converted from and to the
    stored value (:meth:`from_ui`, :meth:`display`), edited (:meth:`input_options`) and validated (:meth:`clean`).

    Parameters
    ----------
    name: str
        The field of :class:`service.models.ServiceSettings`.
    group: str
        ``"config_db"``, ``"data_db"``, ``"mqtt"``, ``"web"`` or ``"email"``.
    label: str
        A human readable label.
    env_var: str
        The environment variable that locks the setting.
    key: str
        The key in the settings dict of the group, e.g. ``settings.KRAKEN_MQTT``.
    default: Any
        The built-in default, used if the key is missing in the settings dict.
    help_text: str or None
        An explanation shown on the settings page.
    max_length: int
        The maximum length of a text, as in the model.
    """

    is_secret: ClassVar[bool] = False

    name: str
    group: str
    label: str
    env_var: str
    key: str
    default: Any = None
    help_text: str | None = None
    max_length: int = 255

    @property
    def settings_dict(self) -> dict[str, Any]:
        """Return the settings dict of the group, the environment/default layer."""
        result: dict[str, Any] = getattr(settings, GROUP_SETTINGS[self.group])
        return result

    def from_env(self, raw: str) -> Any:
        """Parse the environment variable into the value of the settings dict."""
        return text(raw)

    def check_env(self, current: Any) -> None:
        """
        Raise ValueError if `current`, the value of the environment variable (see :meth:`from_env`), is invalid. The
        server does not start then, see :func:`service.effective.environment_errors`. Only the hosts are checked.
        """

    def from_ui(self, stored: Any) -> Any:
        """Convert the stored value to the value of the settings dict."""
        return stored

    def display(self, current: Any) -> Any:
        """Convert the value of the settings dict to the representation shown and edited on the settings page."""
        return current

    def input_options(self) -> dict[str, Any]:
        """Return how the value is edited: ``type``, ``min``, ``max``, ``step`` and ``choices``."""
        return {"type": "string", "min": None, "max": None, "step": None, "choices": None}

    def clean(self, raw: Any) -> Any:
        """
        Validate and normalize a value sent by the settings page.

        Parameters
        ----------
        raw: Any
            The value sent, not None.

        Returns
        -------
        Any
            The value as stored, None to clear the setting.

        Raises
        ------
        ValueError
            If the value is invalid.
        """
        return _string(raw, self.max_length)


@dataclass(frozen=True, kw_only=True)
class OptionalTextField(FieldSpec):
    """A text that may be unset. An empty environment variable (or secret file) means "not set"."""

    def from_env(self, raw: str) -> str | None:
        return optional_text(raw)


@dataclass(frozen=True, kw_only=True)
class ServerField(OptionalTextField):
    """
    A single hostname or IP address with an optional port, e.g. the SMTP server.

    Parameters
    ----------
    replaces: dict
        The setting that a port in the server replaces, by the key ``port``, e.g. ``{"port": "email_port"}``.
    """

    replaces: dict[str, str]

    def replaced_parts(self, server: str | None) -> list[str]:
        """Return ``["port"]`` if the server names a port, which replaces the port setting. Else (or invalid) none."""
        try:
            return ["port"] if server and parse_server(server)[1] is not None else []
        except ValueError:
            return []

    def check_env(self, current: Any) -> None:
        if current is not None:
            parse_server(current)

    def clean(self, raw: Any) -> str | None:
        server = super().clean(raw)
        return None if server is None else format_server(*parse_server(server))


@dataclass(frozen=True, kw_only=True)
class UsernameField(OptionalTextField):
    """A user name."""

    label: str = "Username"


@dataclass(frozen=True, kw_only=True)
class SenderField(OptionalTextField):
    """The sender of the emails: an address, optionally with a name, e.g. ``Kraken <kraken@example.com>``."""

    def clean(self, raw: Any) -> str | None:
        sender = super().clean(raw)
        if sender is not None:
            name, address = parseaddr(sender, strict=True)
            try:
                validate_email(address)
            except ValidationError as exc:
                raise ValueError(
                    "Must be an email address, e.g. kraken@example.com or Kraken <kraken@example.com>."
                ) from exc
            sender = formataddr((name, address)) if name else address
        return sender


@dataclass(frozen=True, kw_only=True)
class PasswordField(FieldSpec):
    """A password. It is write-only and not stripped: leading or trailing spaces may be part of it."""

    is_secret: ClassVar[bool] = True

    label: str = "Password"

    def from_env(self, raw: str) -> str | None:
        return optional_text(raw)

    def clean(self, raw: Any) -> str | None:
        if not isinstance(raw, str):
            raise ValueError("Must be a string or null.")
        if len(raw) > self.max_length:
            raise ValueError(f"At most {self.max_length} characters are allowed.")
        return raw or None


@dataclass(frozen=True, kw_only=True)
class NumberField(FieldSpec):
    """
    A number between ``min_value`` and ``max_value`` (inclusive).

    Parameters
    ----------
    min_value, max_value: int or float
        The bounds.
    """

    min_value: float
    max_value: float

    def from_env(self, raw: str) -> Any:
        return float(raw)

    def input_options(self) -> dict[str, Any]:
        return {"type": "number", "min": self.min_value, "max": self.max_value, "step": None, "choices": None}

    def clean(self, raw: Any) -> Any:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError("Must be a number.")
        self._check_bounds(raw)
        return float(raw)

    def _check_bounds(self, number: float) -> None:
        if not self.min_value <= number <= self.max_value:
            raise ValueError(f"Must be between {self.min_value:g} and {self.max_value:g}.")


@dataclass(frozen=True, kw_only=True)
class IntegerField(NumberField):
    """An integer between ``min_value`` and ``max_value`` (inclusive)."""

    def from_env(self, raw: str) -> int:
        return int(raw)

    def input_options(self) -> dict[str, Any]:
        return super().input_options() | {"type": "integer", "step": 1}

    def clean(self, raw: Any) -> int:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError("Must be an integer.")
        self._check_bounds(raw)
        return raw


@dataclass(frozen=True, kw_only=True)
class ChoiceField(FieldSpec):
    """
    One of ``choices``, upper case. The case of a value is ignored.

    Parameters
    ----------
    choices: tuple of str
        The allowed values.
    """

    choices: tuple[str, ...]

    def from_env(self, raw: str) -> str:
        return raw.strip().upper()

    def input_options(self) -> dict[str, Any]:
        return super().input_options() | {"type": "choice", "choices": list(self.choices)}

    def clean(self, raw: Any) -> str | None:
        if not isinstance(raw, str):
            raise ValueError("Must be a string or null.")
        choice = raw.strip().upper()
        if choice and choice not in self.choices:
            raise ValueError(f"Must be one of {', '.join(self.choices)}.")
        return choice or None


@dataclass(frozen=True, kw_only=True)
class DatabaseNameField(FieldSpec):
    """The name of a database, at most 63 characters (the limit of PostgreSQL and of MongoDB)."""

    label: str = "Database name"
    max_length: int = 63


@dataclass(frozen=True, kw_only=True)
class MongoDatabaseNameField(DatabaseNameField):
    """The name of a MongoDB database, without the characters MongoDB does not allow."""

    def clean(self, raw: Any) -> str | None:
        name = super().clean(raw)
        if name is not None and INVALID_MONGO_DATABASE_NAME.search(name):
            raise ValueError('A database name must not contain spaces or any of /\\."$*<>:|?')
        return name


@dataclass(frozen=True, kw_only=True)
class TimeoutField(NumberField):
    """The timeout of a database connection in seconds, the same bounds for every database."""

    label: str = "Timeout (s)"
    min_value: float = 0.1
    max_value: float = 60.0


@dataclass(frozen=True, kw_only=True)
class MqttHostsField(FieldSpec):
    """The MQTT brokers, ``host[:port]``, comma-separated."""

    max_length: int = 2048

    def check_env(self, current: Any) -> None:
        parse_hosts(current)

    def clean(self, raw: Any) -> str | None:
        hosts = super().clean(raw)
        if hosts is not None:
            parse_hosts(hosts)
            hosts = ",".join(host.strip() for host in hosts.split(","))
        return hosts


@dataclass(frozen=True, kw_only=True)
class TopicsField(FieldSpec):
    """MQTT topic filters: a list, stored comma-separated. The page may send a list or a string."""

    max_length: int = 4096

    def from_env(self, raw: str) -> list[str]:
        return [item.strip() for item in raw.split(",")]

    def from_ui(self, stored: Any) -> Any:
        return _split_list(stored)

    def display(self, current: Any) -> Any:
        return _join_list(current)

    def clean(self, raw: Any) -> str | None:
        if isinstance(raw, list):
            if not all(isinstance(item, str) for item in raw):
                raise ValueError("Must be a comma-separated string or a list of strings.")
            raw = ",".join(raw)
        topics_string = super().clean(raw)
        if topics_string is None:
            return None
        topics = _split_list(topics_string)
        if not topics:
            raise ValueError("At least one topic is required.")
        for topic in topics:
            validate_topic_filter(topic)
        return ",".join(topics)


# Characters MongoDB does not allow in database names (on any platform).
INVALID_MONGO_DATABASE_NAME = re.compile(r'[/\\. "$*<>:|?\x00]')
