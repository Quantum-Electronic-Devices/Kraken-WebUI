"""
The effective connection settings: environment, admin settings page or built-in default.

Every setting is resolved in this order:

1. An environment variable set explicitly to a non-empty value, or its ``_FILE`` secret (Docker secrets convention),
   wins. The field is *locked*: it cannot be changed on the admin settings page.
2. Otherwise the value stored on the admin settings page (:class:`service.models.ServiceSettings`), if set.
3. Otherwise the built-in default, i.e. ``settings.KRAKEN_CONFIG_DATABASE`` / ``settings.KRAKEN_DATA_DATABASE`` /
   ``settings.KRAKEN_MQTT`` / ``settings.KRAKEN_WEB``. As no environment variable is set at this point, these dicts
   hold the defaults (tests override them with ``override_settings``).

The settings are grouped: ``config_db`` (the sensor configuration database), ``data_db`` (the sensor data database),
``mqtt`` (the MQTT broker and the live data) and ``web`` (the web interface itself: session length and log level).

:func:`describe` returns one dict per setting, which the admin settings page renders generically::

    {
        "name": "realtime_history_size",   # the field name, also the key of PATCH settings/
        "group": "mqtt",                   # "config_db", "data_db", "mqtt" or "web"
        "group_label": "MQTT broker",
        "label": "History size",
        "help": "...",                     # an explanation shown below the input, or None
        "type": "integer",                 # "string", "integer", "number" or "choice"
        "min": 1,                          # numeric types: inclusive bounds, else None
        "max": 100000,
        "step": 1,                         # numeric types: 1 for integers, None for any number ("any")
        "choices": None,                   # type "choice": the allowed values, e.g. ["DEBUG", "INFO", ...]
        "value": 1000,                     # the effective value (None for secrets)
        "default": 1000,                   # the environment/default layer (None for secrets)
        "is_secret": False,                # secrets are write-only
        "is_set": True,                    # whether the effective value is not empty
        "source": "default",               # "environment", "ui" or "default"
        "locked": False,                   # set in the environment, cannot be changed on the page
        "overridden_by": None,             # the field whose value replaces this one, see below
        "env_var": "REALTIME_HISTORY_SIZE",
    }

A choice field, e.g. ``log_level``, has ``"type": "choice"``, ``"choices": ["DEBUG", "INFO", "WARNING", "ERROR",
"CRITICAL"]`` and ``None`` for ``min``, ``max`` and ``step``. The bounds are the ones enforced by
:meth:`FieldSpec.clean`.

Credentials in the host of the configuration database (``mongodb://user:password@host``, see
:mod:`service.mongo_uri`) take precedence over the username and password settings: these are ignored (and described
with ``"overridden_by": "config_db_host"``), and the client gets the credentials from the URI only. The password in the
host is never returned: the host is described with the password replaced by ``********``.

The host of the sensor data database may be a URL (``postgres://user:password@host:port/dbname``, see
:mod:`service.postgres`). Each part it gives (user, password, database name) replaces its separate setting, which is
described with ``"overridden_by": "data_db_host"``; the parts it leaves out are taken from the separate settings. Its
password is masked like that of the configuration database.

The values of the settings page are cached in the process. The cache is replaced when the row is saved (see
:mod:`service.signals`), so reading the settings is cheap. If the table does not exist yet (before ``migrate``) or
the database cannot be read, the environment and the defaults are used.

The settings are read from the event loop of the ASGI server, too (the MQTT listener), where the ORM must not be used.
If the cache is empty there, the row is read once in a helper thread.
"""

import asyncio
import logging
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from django.conf import settings
from django.db import DatabaseError, connections

from config.env import env, is_set, optional_text, text
from realtime.hosts import parse_hosts
from realtime.topics import validate_topic_filter
from service import mongo_uri, postgres

if TYPE_CHECKING:
    from service.models import ServiceSettings

logger = logging.getLogger(__name__)

Source = Literal["environment", "ui", "default"]

GROUP_CONFIG_DB = "config_db"
GROUP_DATA_DB = "data_db"
GROUP_MQTT = "mqtt"
GROUP_WEB = "web"
GROUPS = (GROUP_CONFIG_DB, GROUP_DATA_DB, GROUP_MQTT, GROUP_WEB)
# The groups whose connection can be tested on the settings page.
CONNECTION_GROUPS = (GROUP_CONFIG_DB, GROUP_DATA_DB, GROUP_MQTT)
GROUP_LABELS = {
    GROUP_CONFIG_DB: "Configuration database",
    GROUP_DATA_DB: "Sensor data database",
    GROUP_MQTT: "MQTT broker",
    GROUP_WEB: "Web interface",
}
# The settings dict of each group, the environment/default layer.
GROUP_SETTINGS = {
    GROUP_CONFIG_DB: "KRAKEN_CONFIG_DATABASE",
    GROUP_DATA_DB: "KRAKEN_DATA_DATABASE",
    GROUP_MQTT: "KRAKEN_MQTT",
    GROUP_WEB: "KRAKEN_WEB",
}

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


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
        ``"config_db"``, ``"data_db"``, ``"mqtt"`` or ``"web"``.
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
class UsernameField(FieldSpec):
    """A user name. An empty environment variable (or secret file) means "not set"."""

    label: str = "Username"

    def from_env(self, raw: str) -> str | None:
        return optional_text(raw)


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
class HostField(FieldSpec):
    """
    The host of a database: a URL that may contain the credentials and other parts, which then replace the separate
    settings of its group. The password in the URL is masked on the settings page.

    Parameters
    ----------
    replaces: dict
        The settings that a part of the URL replaces, by key of the settings dict (``username``, ``password``,
        ``database``).
    """

    # The module that encodes, masks and unmasks the credentials of the URL, see service.uri_credentials.
    uris: ClassVar[Any]

    label: str = "Host"
    max_length: int = 2048
    replaces: dict[str, str]

    def from_env(self, raw: str) -> str | None:
        host = optional_text(raw)
        return None if host is None else self.uris.encode_credentials(host)

    def from_ui(self, stored: Any) -> Any:
        return self.uris.encode_credentials(stored)

    def display(self, current: Any) -> Any:
        return self.uris.mask(current)

    def clean(self, raw: Any) -> str | None:
        host = super().clean(raw)
        if host is not None:
            host = self.uris.encode_credentials(host)
            if self.uris.is_masked(host):
                host = self.uris.unmask(host, resolve(self)[0])
            self.check(host)
        return host

    def check(self, host: str) -> None:
        """Raise ValueError if the host is invalid."""

    def replaced_parts(self, host: str | None) -> list[str]:
        """Return the keys of :attr:`replaces` whose settings the host replaces."""
        raise NotImplementedError

    def part_label(self, key: str) -> str:
        """Name the part of the host that replaces the setting of the key, e.g. ``"user name"``."""
        return PART_LABELS[key]


@dataclass(frozen=True, kw_only=True)
class MongoHostField(HostField):
    """The MongoDB connection string. Its credentials replace both the username and the password."""

    uris: ClassVar[Any] = mongo_uri

    def check(self, host: str) -> None:
        if not host.startswith(mongo_uri.SCHEMES):
            raise ValueError("Must be a MongoDB connection string starting with mongodb:// or mongodb+srv://.")

    def replaced_parts(self, host: str | None) -> list[str]:
        return list(self.replaces) if mongo_uri.credentials(host) is not None else []

    def part_label(self, key: str) -> str:
        return "credentials"


@dataclass(frozen=True, kw_only=True)
class PostgresHostField(HostField):
    """The PostgreSQL host: ``hostname[:port]`` or a URL. Each part of the URL replaces its own setting."""

    uris: ClassVar[Any] = postgres

    def check(self, host: str) -> None:
        postgres.parse_host(host)

    def replaced_parts(self, host: str | None) -> list[str]:
        parts = postgres.url_parts(host)
        return [key for key in self.replaces if key in parts]


@dataclass(frozen=True, kw_only=True)
class MqttHostsField(FieldSpec):
    """The MQTT brokers, ``host[:port]``, comma-separated."""

    max_length: int = 2048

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
PART_LABELS = {"username": "user name", "password": "password", "database": "database name"}

FIELDS: tuple[FieldSpec, ...] = (
    MongoHostField(
        name="config_db_host",
        group=GROUP_CONFIG_DB,
        env_var="SENSORS_DATABASE_HOST",
        key="host",
        default="mongodb://localhost:27017",
        help_text="URL mongodb://user:password@host:port or mongodb+srv://user:password@host.",
        replaces={"username": "config_db_username", "password": "config_db_password"},
    ),
    UsernameField(
        name="config_db_username", group=GROUP_CONFIG_DB, env_var="SENSORS_DATABASE_USERNAME", key="username"
    ),
    PasswordField(
        name="config_db_password", group=GROUP_CONFIG_DB, env_var="SENSORS_DATABASE_PASSWORD", key="password"
    ),
    MongoDatabaseNameField(
        name="config_db_name",
        group=GROUP_CONFIG_DB,
        env_var="SENSORS_DATABASE_NAME",
        key="database",
        default="sensor_config",
    ),
    TimeoutField(
        name="config_db_timeout",
        group=GROUP_CONFIG_DB,
        env_var="SENSORS_DATABASE_TIMEOUT",
        key="timeout",
        default=2.0,
        help_text="Server selection timeout of the configuration database in seconds.",
    ),
    PostgresHostField(
        name="data_db_host",
        group=GROUP_DATA_DB,
        env_var="DATABASE_HOST",
        key="host",
        help_text="Hostname[:port] or URL postgres://user:password@host:port/dbname.",
        replaces={"username": "data_db_username", "password": "data_db_password", "database": "data_db_name"},
    ),
    UsernameField(name="data_db_username", group=GROUP_DATA_DB, env_var="DATABASE_USER", key="username"),
    PasswordField(name="data_db_password", group=GROUP_DATA_DB, env_var="DATABASE_PASSWORD", key="password"),
    DatabaseNameField(
        name="data_db_name", group=GROUP_DATA_DB, env_var="DATABASE_NAME", key="database", default="sensors"
    ),
    TimeoutField(
        name="data_db_timeout",
        group=GROUP_DATA_DB,
        env_var="DATABASE_TIMEOUT",
        key="timeout",
        default=5.0,
        help_text="Timeout of the connection and of every statement in seconds.",
    ),
    MqttHostsField(
        name="mqtt_hosts",
        group=GROUP_MQTT,
        label="Brokers",
        env_var="MQTT_HOST",
        key="hosts",
        default="localhost",
        help_text="Comma-separated host[:port], tried in order. Default port 1883.",
    ),
    UsernameField(name="mqtt_username", group=GROUP_MQTT, env_var="MQTT_CLIENT_USER", key="username"),
    PasswordField(name="mqtt_password", group=GROUP_MQTT, env_var="MQTT_CLIENT_PASSWORD", key="password"),
    TopicsField(
        name="mqtt_topics",
        group=GROUP_MQTT,
        label="Subscribed topics",
        env_var="MQTT_SUBSCRIBE_TOPICS",
        key="topics",
        default=["#"],
        help_text="Comma-separated MQTT filters, + and # allowed.",
    ),
    IntegerField(
        name="realtime_history_size",
        group=GROUP_MQTT,
        label="History size",
        env_var="REALTIME_HISTORY_SIZE",
        key="history_size",
        default=1000,
        min_value=1,
        max_value=100_000,
        help_text="Number of data points kept in memory per channel.",
    ),
    IntegerField(
        name="session_days",
        group=GROUP_WEB,
        label="Session length (days)",
        env_var="DJANGO_SESSION_DAYS",
        key="session_days",
        default=14,
        min_value=1,
        max_value=365,
        help_text=(
            'How long a login with "keep me signed in" lasts. Applies to future logins; existing sessions keep '
            "their expiry. Without the box, the session ends when the browser is closed."
        ),
    ),
    ChoiceField(
        name="log_level",
        group=GROUP_WEB,
        label="Log level",
        env_var="LOG_LEVEL",
        key="log_level",
        default="INFO",
        choices=LOG_LEVELS,
        help_text="Minimum level of the messages written to the log. Takes effect immediately.",
    ),
)
FIELDS_BY_NAME: dict[str, FieldSpec] = {spec.name: spec for spec in FIELDS}
# The hosts that replace other settings of their group.
HOST_FIELDS: tuple[HostField, ...] = tuple(spec for spec in FIELDS if isinstance(spec, HostField))

# The stored values and the last change, see :func:`ui_values` and :func:`last_change`
_cache: tuple[dict[str, Any], dict[str, Any]] | None = None  # pylint: disable=invalid-name
_cache_lock = threading.Lock()


def values_of(instance: "ServiceSettings") -> dict[str, Any]:
    """
    Return the fields set on the settings page.

    Parameters
    ----------
    instance: ServiceSettings
        The stored settings.

    Returns
    -------
    dict
        The field names and stored values of all fields that are not None.
    """
    values = {spec.name: getattr(instance, spec.name) for spec in FIELDS}
    return {name: value for name, value in values.items() if value is not None}


def change_of(instance: "ServiceSettings | None") -> dict[str, Any]:
    """
    Return when and by whom the settings were last changed on the settings page.

    Parameters
    ----------
    instance: ServiceSettings or None
        The stored settings, None if nothing was stored yet.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``, the time in ISO 8601 format.
    """
    updated_at = instance.updated_at if instance is not None else None
    updated_by = instance.updated_by if instance is not None else None
    return {
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
        "updated_by": updated_by.get_username() if updated_by is not None else None,
    }


def _query() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """
    Read the stored values and the last change from the database. None if the database cannot be read (e.g. before
    ``migrate``).
    """
    from service.models import ServiceSettings  # pylint: disable=import-outside-toplevel

    try:
        instance = ServiceSettings.objects.filter(pk=1).select_related("updated_by").first()
    except DatabaseError as exc:
        logger.debug("Cannot read the service settings, using the environment and defaults: %s", exc)
        return None
    return ({} if instance is None else values_of(instance)), change_of(instance)


def _query_in_thread() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Run :func:`_query` in this (helper) thread and close the database connection of the thread afterwards."""
    try:
        return _query()
    finally:
        connections.close_all()


def _load() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Read the stored values, in a helper thread if called from an event loop, where the ORM must not be used."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _query()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="service-settings") as executor:
        return executor.submit(_query_in_thread).result()


def ui_values() -> dict[str, Any]:
    """
    Return the values set on the admin settings page.

    Returns
    -------
    dict
        The field names and stored values of all fields that are set. Empty if the database cannot be read; this
        result is not cached, so the database is read again on the next call.
    """
    stored = _stored()
    return stored[0] if stored is not None else {}


def last_change() -> dict[str, Any]:
    """
    Return when and by whom the settings were last changed on the settings page, see :func:`change_of`.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``. Both None if the database cannot be read; this
        result is not cached either.
    """
    stored = _stored()
    return stored[1] if stored is not None else change_of(None)


def _stored() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return the cached values and last change, read from the database on first use. None if it cannot be read."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        if _cache is not None:
            return _cache
    stored = _load()
    if stored is None:
        return None
    with _cache_lock:
        if _cache is None:  # A concurrent save may have stored newer values in the meantime
            _cache = stored
        return _cache


def store(instance: "ServiceSettings") -> None:
    """
    Replace the cached values and the last change with those of the saved settings.

    Parameters
    ----------
    instance: ServiceSettings
        The settings just saved.
    """
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = values_of(instance), change_of(instance)


def invalidate() -> None:
    """Forget the cached values. They are read from the database on the next use."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = None


def resolve(spec: FieldSpec, overrides: dict[str, Any] | None = None) -> tuple[Any, Source]:
    """
    Return the effective value of a setting and where it comes from.

    Parameters
    ----------
    spec: FieldSpec
        The setting.
    overrides: dict or None, default=None
        Stored values (not saved yet) that replace those of the settings page, e.g. to test a connection. A value of
        None clears the setting.

    Returns
    -------
    tuple
        The value, in the format of the settings dict, and the source: ``"environment"``, ``"ui"`` or ``"default"``.
    """
    if is_set(spec.env_var):
        return env(spec.env_var, cast=spec.from_env), "environment"
    values = ui_values()
    if overrides is not None and spec.name in overrides:
        values = values | {spec.name: overrides[spec.name]}
    stored = values.get(spec.name)
    if stored is not None:
        return spec.from_ui(stored), "ui"
    return spec.settings_dict.get(spec.key, spec.default), "default"


def value(name: str) -> Any:
    """
    Return the effective value of a single setting.

    Parameters
    ----------
    name: str
        The name of the setting, e.g. ``"realtime_history_size"``.

    Returns
    -------
    Any
        The value in the format of the settings dict.
    """
    return resolve(FIELDS_BY_NAME[name])[0]


def is_locked(name: str) -> bool:
    """Return True if the setting is given in the environment and cannot be changed on the settings page."""
    return is_set(FIELDS_BY_NAME[name].env_var)


def _group_settings(group: str, overrides: dict[str, Any] | None) -> dict[str, Any]:
    return {spec.key: resolve(spec, overrides)[0] for spec in FIELDS if spec.group == group}


def config_database_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Return the effective settings of the sensor configuration database.

    Parameters
    ----------
    overrides: dict or None, default=None
        Unsaved values of the settings page, see :func:`resolve`.

    Returns
    -------
    dict
        The keys ``host``, ``username``, ``password``, ``database`` and ``timeout``, like
        ``settings.KRAKEN_CONFIG_DATABASE``.
    """
    return _group_settings(GROUP_CONFIG_DB, overrides)


def config_database_credentials(config: dict[str, Any]) -> dict[str, Any]:
    """
    Return the credential options of the MongoDB client of the configuration database.

    Credentials in the host URI take precedence: then the separate username and password are ignored, as passing both
    to pymongo would conflict.

    Parameters
    ----------
    config: dict
        The settings, see :func:`config_database_settings`.

    Returns
    -------
    dict
        ``username`` and ``password`` (only those that are set) for :class:`pymongo.MongoClient`, empty if the host
        contains credentials.
    """
    if mongo_uri.credentials(config["host"]) is not None:
        return {}
    return {key: config[key] for key in ("username", "password") if config.get(key)}


def _ignored(names: list[str]) -> str | None:
    """Describe the settings that are set although they are ignored, e.g. ``"DATABASE_USER is"``. None if none."""
    ignored = []
    for name in names:
        spec = FIELDS_BY_NAME[name]
        current, source = resolve(spec)
        if current and source != "default":
            ignored.append(f"the {spec.label.lower()} stored on the settings page" if source == "ui" else spec.env_var)
    if not ignored:
        return None
    return _join(ignored) + (" is" if len(ignored) == 1 else " are")


def _join(items: list[str]) -> str:
    """Join words like ``"a, b and c"``."""
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else items[0]


def overridden_fields() -> dict[str, str]:
    """
    Return the settings replaced by the host of their group.

    Returns
    -------
    dict
        The names of the replaced settings and of the host field replacing them: the username and password of the
        configuration database if its host contains credentials, and the username, password and database name of
        the sensor data database that its URL gives.
    """
    result: dict[str, str] = {}
    for host in HOST_FIELDS:
        for key in host.replaced_parts(value(host.name)):
            result[host.replaces[key]] = host.name
    return result


def warn_ignored_credentials() -> None:
    """
    Warn if a host replaces settings that are set, too: the username or password of the configuration database by
    credentials in its host, or the username, password or database name of the sensor data database by its URL.
    """
    for spec in HOST_FIELDS:
        host = value(spec.name)
        parts = spec.replaced_parts(host)
        ignored = _ignored([spec.replaces[key] for key in parts])
        if ignored:
            logger.warning(
                "The host of the %s (%s) contains the %s. They are used, %s ignored.",
                GROUP_LABELS[spec.group].lower(),
                spec.display(host),
                _join(list(dict.fromkeys(spec.part_label(key) for key in parts))),
                ignored,
            )


def data_database_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Return the effective settings of the sensor data database (PostgreSQL).

    Parameters
    ----------
    overrides: dict or None, default=None
        Unsaved values of the settings page, see :func:`resolve`.

    Returns
    -------
    dict
        The keys ``host`` (None if not configured), ``username``, ``password``, ``database`` and ``timeout``, like
        ``settings.KRAKEN_DATA_DATABASE``. A URL in ``host`` is returned as is: its parts win over the other keys
        when connecting, see :func:`service.postgres.connect`.
    """
    return _group_settings(GROUP_DATA_DB, overrides)


def mqtt_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Return the effective settings of the MQTT broker.

    Parameters
    ----------
    overrides: dict or None, default=None
        Unsaved values of the settings page, see :func:`resolve`.

    Returns
    -------
    dict
        The keys ``hosts``, ``username``, ``password``, ``topics`` and ``history_size``, like ``settings.KRAKEN_MQTT``.
    """
    return _group_settings(GROUP_MQTT, overrides)


def describe() -> list[dict[str, Any]]:
    """
    Describe every setting for the admin settings page. The values of secrets are never returned.

    Returns
    -------
    list of dict
        One dict per setting with the keys ``name``, ``group``, ``group_label``, ``label``, ``help``, ``type``,
        ``min``, ``max``, ``step``, ``choices``, ``value`` (None for secrets), ``default`` (None for secrets),
        ``is_secret``, ``is_set`` (whether the effective value is not empty), ``source`` (``"environment"``,
        ``"ui"`` or ``"default"``), ``locked``, ``overridden_by`` (the host field that replaces the setting, see
        :func:`overridden_fields`, else None) and ``env_var``. See the module docstring for an example.
    """
    result = []
    overridden = overridden_fields()
    for spec in FIELDS:
        current, source = resolve(spec)
        default = spec.settings_dict.get(spec.key, spec.default)
        result.append(
            {
                "name": spec.name,
                "group": spec.group,
                "group_label": GROUP_LABELS[spec.group],
                "label": spec.label,
                "help": spec.help_text,
                **spec.input_options(),
                "value": None if spec.is_secret else spec.display(current),
                "default": None if spec.is_secret else spec.display(default),
                "is_secret": spec.is_secret,
                "is_set": current not in (None, "", []),
                "source": source,
                "locked": source == "environment",
                "overridden_by": overridden.get(spec.name),
                "env_var": spec.env_var,
            }
        )
    return result
