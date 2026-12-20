"""
The effective connection settings: environment, admin settings page or built-in default.

Every setting is resolved in this order:

1. An environment variable set explicitly to a non-empty value (also in ``.env``), or its ``_FILE`` secret (Docker
   secrets convention), wins. The field is *locked*: it cannot be changed on the admin settings page. The variables
   are read by the models of :mod:`config.env_models` (each setting names its model and field), every time.
2. Otherwise the value stored on the admin settings page (:class:`service.models.ServiceSettings`), if set.
3. Otherwise the built-in default, i.e. ``settings.KRAKEN_CONFIG_DATABASE`` / ``settings.KRAKEN_DATA_DATABASE`` /
   ``settings.KRAKEN_MQTT`` / ``settings.KRAKEN_WEB`` / ``settings.KRAKEN_EMAIL``. As no environment variable is set at
   this point, these dicts hold the defaults (tests override them with ``override_settings``).

The settings are grouped: ``config_db`` (the sensor configuration database), ``data_db`` (the sensor data database),
``mqtt`` (the MQTT broker and the live data), ``web`` (the web interface itself: session length and log level) and
``email`` (the SMTP server that sends the emails, see :mod:`service.mail`). The kinds of fields are defined in
:mod:`service.fields`.

:func:`describe` returns one dict per setting, which the admin settings page renders generically::

    {
        "name": "realtime_history_size",   # the field name, also the key of PATCH settings/
        "group": "mqtt",                   # "config_db", "data_db", "mqtt", "web" or "email"
        "group_label": "MQTT broker",
        "label": "History size",
        "help": "...",                     # an explanation shown below the input, or None
        "placeholder": None,               # an example shown in the empty input instead of the default, or None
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
        "sent_to": None,                   # passwords: the settings naming their server, see below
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

The SMTP server is a URL, too (``smtp+ssl://user:password@host:port``, see :mod:`service.smtp_url`). Its user and its
password replace the username and the password settings each, like the parts of the URL of the sensor data database
(``"overridden_by": "email_host"``), and its password is masked the same way.

A password is only sent to the server it was stored for. The settings that name that server are listed in
:data:`PASSWORD_DESTINATIONS` (described as ``"sent_to"`` of the password): a change of them on the settings page, also
for a connection test, requires the current password (stored on the page or set in the environment) to be entered to
confirm the change, unless a new password is set with it (see :func:`service.validation.clean_values`); the page asks
for it in a dialog. The entered password is only compared with the current one, never stored.

The values of the settings page are cached in the process. The cache is replaced when the row is saved (see
:mod:`service.signals`), so reading the settings is cheap. If the table does not exist yet (before ``migrate``) or
the database cannot be read, the environment and the defaults are used.

The settings are read from the event loop of the ASGI server, too (the MQTT listener), where the ORM must not be used.
If the cache is empty there, the row is read once in a helper thread.
"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections

from config.env_models import (
    LOG_LEVELS,
    ConfigDatabaseSettings,
    DataDatabaseSettings,
    EmailSettings,
    KrakenSettings,
    MqttSettings,
    RealtimeSettings,
    WebSettings,
)
from config.settings_sources import is_set, read_settings
from service import mongo_uri, postgres, smtp_url
from service.fields import (  # pylint: disable=unused-import  # GROUPS and CONNECTION_GROUPS: effective.<name>
    CONNECTION_GROUPS,
    GROUP_CONFIG_DB,
    GROUP_DATA_DB,
    GROUP_EMAIL,
    GROUP_LABELS,
    GROUP_MQTT,
    GROUP_WEB,
    GROUPS,
    ChoiceField,
    DatabaseNameField,
    FieldSpec,
    IntegerField,
    MongoDatabaseNameField,
    MqttHostsField,
    PasswordField,
    SenderField,
    TimeoutField,
    TopicsField,
    UsernameField,
)

if TYPE_CHECKING:
    from service.models import AccountsChange, ServiceSettings

logger = logging.getLogger(__name__)

Source = Literal["environment", "ui", "default"]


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

    def from_env(self, current: Any) -> str | None:
        return None if current is None else self.uris.encode_credentials(current)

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

    def check_env(self, current: Any) -> None:
        if current is not None:
            self.check(current)

    def replaced_parts(self, host: str | None) -> list[str]:
        """Return the keys of :attr:`replaces` whose settings the host replaces."""
        raise NotImplementedError

    def part_label(self, key: str) -> str:
        """Name the part of the host that replaces the setting of the key, e.g. ``"user name"``."""
        return PART_LABELS[key]

    def subject(self) -> str:
        """Name the host in a message, e.g. ``"host of the configuration database"``."""
        return f"host of the {GROUP_LABELS[self.group].lower()}"


@dataclass(frozen=True, kw_only=True)
class MongoHostField(HostField):
    """The MongoDB connection string. Its credentials replace both the username and the password."""

    uris: ClassVar[Any] = mongo_uri

    def check(self, host: str) -> None:
        if not host.startswith(mongo_uri.SCHEMES):
            raise ValueError("Must be a MongoDB connection string starting with mongodb:// or mongodb+srv://.")
        mongo_uri.check(host)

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
class SmtpServerField(HostField):
    """
    The SMTP server: a URL whose scheme selects the encryption, e.g. ``smtp+ssl://example.com``, see
    :mod:`service.smtp_url`. Its user name and password replace their own settings.
    """

    uris: ClassVar[Any] = smtp_url

    max_length: int = 255

    def clean(self, raw: Any) -> str | None:
        server = super().clean(raw)
        return None if server is None else smtp_url.parse(server).url

    def check(self, host: str) -> None:
        smtp_url.parse(host)

    def replaced_parts(self, host: str | None) -> list[str]:
        server = _smtp_server(host)
        parts = {"username": server.username, "password": server.password} if server else {}
        return [key for key in self.replaces if parts.get(key) is not None]

    def subject(self) -> str:
        return "URL of the SMTP server"


PART_LABELS = {"username": "user name", "password": "password", "database": "database name"}

FIELDS: tuple[FieldSpec, ...] = (
    MongoHostField(
        name="config_db_host",
        group=GROUP_CONFIG_DB,
        environment=ConfigDatabaseSettings,
        env_field="host",
        key="host",
        help_text="URL mongodb://user:password@host:port or mongodb+srv://user:password@host.",
        replaces={"username": "config_db_username", "password": "config_db_password"},
    ),
    UsernameField(
        name="config_db_username",
        group=GROUP_CONFIG_DB,
        environment=ConfigDatabaseSettings,
        env_field="user",
        key="username",
    ),
    PasswordField(
        name="config_db_password",
        group=GROUP_CONFIG_DB,
        environment=ConfigDatabaseSettings,
        env_field="password",
        key="password",
    ),
    MongoDatabaseNameField(
        name="config_db_name",
        group=GROUP_CONFIG_DB,
        environment=ConfigDatabaseSettings,
        env_field="name",
        key="database",
    ),
    TimeoutField(
        name="config_db_timeout",
        group=GROUP_CONFIG_DB,
        environment=ConfigDatabaseSettings,
        env_field="timeout",
        key="timeout",
        help_text="Server selection timeout of the configuration database in seconds.",
    ),
    PostgresHostField(
        name="data_db_host",
        group=GROUP_DATA_DB,
        environment=DataDatabaseSettings,
        env_field="host",
        key="host",
        help_text="URL postgres://user:password@host:port/dbname or a hostname[:port].",
        replaces={"username": "data_db_username", "password": "data_db_password", "database": "data_db_name"},
    ),
    UsernameField(
        name="data_db_username", group=GROUP_DATA_DB, environment=DataDatabaseSettings, env_field="user", key="username"
    ),
    PasswordField(
        name="data_db_password",
        group=GROUP_DATA_DB,
        environment=DataDatabaseSettings,
        env_field="password",
        key="password",
    ),
    DatabaseNameField(
        name="data_db_name", group=GROUP_DATA_DB, environment=DataDatabaseSettings, env_field="name", key="database"
    ),
    TimeoutField(
        name="data_db_timeout",
        group=GROUP_DATA_DB,
        environment=DataDatabaseSettings,
        env_field="timeout",
        key="timeout",
        help_text="Timeout of the connection and of every statement in seconds.",
    ),
    MqttHostsField(
        name="mqtt_hosts",
        group=GROUP_MQTT,
        label="Brokers",
        environment=MqttSettings,
        env_field="host",
        key="hosts",
        help_text="Comma-separated host[:port], tried in order. Default port 1883.",
    ),
    UsernameField(
        name="mqtt_username", group=GROUP_MQTT, environment=MqttSettings, env_field="client_user", key="username"
    ),
    PasswordField(
        name="mqtt_password", group=GROUP_MQTT, environment=MqttSettings, env_field="client_password", key="password"
    ),
    TopicsField(
        name="mqtt_topics",
        group=GROUP_MQTT,
        label="Subscribed topics",
        environment=MqttSettings,
        env_field="subscribe_topics",
        key="topics",
        help_text="Comma-separated MQTT filters, + and # allowed.",
    ),
    IntegerField(
        name="realtime_history_size",
        group=GROUP_MQTT,
        label="History size",
        environment=RealtimeSettings,
        env_field="history_size",
        key="history_size",
        min_value=1,
        max_value=100_000,
        help_text="Number of data points kept in memory per channel.",
    ),
    SmtpServerField(
        name="email_host",
        group=GROUP_EMAIL,
        label="SMTP server",
        environment=EmailSettings,
        env_field="smtp_host",
        key="host",
        placeholder=smtp_url.EXAMPLE,
        help_text="URL smtp+ssl://user:password@host:port, smtp+tls://… (STARTTLS) or smtp://… (unencrypted).",
        replaces={"username": "email_username", "password": "email_password"},
    ),
    UsernameField(
        name="email_username", group=GROUP_EMAIL, environment=EmailSettings, env_field="smtp_host_user", key="username"
    ),
    PasswordField(
        name="email_password",
        group=GROUP_EMAIL,
        environment=EmailSettings,
        env_field="smtp_host_password",
        key="password",
    ),
    SenderField(
        name="email_from",
        group=GROUP_EMAIL,
        label="Sender",
        environment=EmailSettings,
        env_field="smtp_from",
        key="sender",
        help_text="The sender of the emails, e.g. Kraken <kraken@example.com>.",
    ),
    TimeoutField(
        name="email_timeout",
        group=GROUP_EMAIL,
        environment=EmailSettings,
        env_field="smtp_timeout",
        key="timeout",
        help_text="Timeout of the connection to the SMTP server in seconds.",
    ),
    IntegerField(
        name="session_days",
        group=GROUP_WEB,
        label="Session length (days)",
        environment=WebSettings,
        env_field="django_session_days",
        key="session_days",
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
        environment=WebSettings,
        env_field="log_level",
        key="log_level",
        choices=LOG_LEVELS,
        help_text="Minimum level of the messages written to the log. Takes effect immediately.",
    ),
)
FIELDS_BY_NAME: dict[str, FieldSpec] = {spec.name: spec for spec in FIELDS}
# The hosts that replace other settings of their group.
HOST_FIELDS: tuple[HostField, ...] = tuple(spec for spec in FIELDS if isinstance(spec, HostField))

# The settings that name the server a password is sent to, by the name of the password, see the module docstring.
PASSWORD_DESTINATIONS: dict[str, tuple[str, ...]] = {
    "config_db_password": ("config_db_host",),
    "data_db_password": ("data_db_host",),
    "mqtt_password": ("mqtt_hosts",),
    "email_password": ("email_host",),
}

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


def change_of(instance: "ServiceSettings | AccountsChange | None") -> dict[str, Any]:
    """
    Return when and by whom the settings were last changed on the settings page, or the user accounts (see
    :func:`service.users.last_change`).

    Parameters
    ----------
    instance: ServiceSettings, AccountsChange or None
        The stored settings or the stored change of the user accounts, None if nothing was stored yet.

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
    return ({} if instance is None else values_of(instance)), _cached_change(instance)


def _cached_change(instance: "ServiceSettings | None") -> dict[str, Any]:
    """
    The last change as it is cached: ``{"updated_at": str or None, "updated_by": the id of the user or None}``. The
    user is kept by its id, not its name, so that :func:`last_change` shows the current name of a user renamed since.
    """
    updated_at = instance.updated_at if instance is not None else None
    return {
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
        "updated_by": instance.updated_by_id if instance is not None else None,
    }


def _username_of(user_id: Any) -> str | None:
    """The current username of the user with the id ``user_id``, None if there is no such user (anymore)."""
    return get_user_model().objects.filter(pk=user_id).values_list("username", flat=True).first()


def _username_in_thread(user_id: Any) -> str | None:
    """Run :func:`_username_of` in this (helper) thread and close the database connection of the thread afterwards."""
    try:
        return _username_of(user_id)
    finally:
        connections.close_all()


def _current_username(user_id: Any) -> str | None:
    """:func:`_username_of`, in a helper thread if called from an event loop, where the ORM must not be used."""
    if user_id is None:
        return None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            return _username_of(user_id)
        except DatabaseError as exc:
            logger.debug("Cannot read the user who last changed the settings: %s", exc)
            return None
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="service-settings") as executor:
        return executor.submit(_username_in_thread, user_id).result()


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
    Return when and by whom the settings were last changed on the settings page, see :func:`change_of`. The time is
    cached with the values; the name is read on every call, so that a user renamed since is shown with the new name,
    and a user deleted since as None.

    Returns
    -------
    dict
        ``{"updated_at": str or None, "updated_by": str or None}``. Both None if the database cannot be read; this
        result is not cached either.
    """
    stored = _stored()
    if stored is None:
        return change_of(None)
    return {"updated_at": stored[1]["updated_at"], "updated_by": _current_username(stored[1]["updated_by"])}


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
        _cache = values_of(instance), _cached_change(instance)


def invalidate() -> None:
    """Forget the cached values. They are read from the database on the next use."""
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = None


Environments = dict[type[KrakenSettings], KrakenSettings]


def read_environments(specs: tuple[FieldSpec, ...] = FIELDS) -> Environments:
    """
    Read the environment of the settings: each model of :mod:`config.env_models` once, so that a group of settings is
    read at the same time, and each secret file once.

    Parameters
    ----------
    specs: tuple of FieldSpec, default=FIELDS
        The settings.

    Returns
    -------
    dict
        The settings read from the environment, by model.
    """
    return {model: read_settings(model) for model in dict.fromkeys(spec.environment for spec in specs)}


def _environment_value(spec: FieldSpec, environments: Environments) -> tuple[bool, Any]:
    """Return whether the setting is given in the environment, and its value there, as in the settings dict."""
    environment = environments[spec.environment]
    if not is_set(environment, spec.env_field):
        return False, None
    return True, spec.from_env(getattr(environment, spec.env_field))


def resolve(
    spec: FieldSpec, overrides: dict[str, Any] | None = None, environments: Environments | None = None
) -> tuple[Any, Source]:
    """
    Return the effective value of a setting and where it comes from.

    Parameters
    ----------
    spec: FieldSpec
        The setting.
    overrides: dict or None, default=None
        Stored values (not saved yet) that replace those of the settings page, e.g. to test a connection. A value of
        None clears the setting.
    environments: dict or None, default=None
        The environment as read by :func:`read_environments`, read again if None.

    Returns
    -------
    tuple
        The value, in the format of the settings dict, and the source: ``"environment"``, ``"ui"`` or ``"default"``.
    """
    locked, current = _environment_value(spec, environments or read_environments((spec,)))
    if locked:
        return current, "environment"
    values = ui_values()
    if overrides is not None and spec.name in overrides:
        values = values | {spec.name: overrides[spec.name]}
    stored = values.get(spec.name)
    if stored is not None:
        return spec.from_ui(stored), "ui"
    return spec.settings_dict.get(spec.key, spec.default), "default"


def environment_errors() -> dict[str, str]:
    """
    Check the hosts set in the environment (``SMTP_HOST``, ``MQTT_HOST``, ``DATABASE_HOST``, ``CONFIG_DATABASE_HOST``)
    and the numbers (the timeouts, ``REALTIME_HISTORY_SIZE`` and ``DJANGO_SESSION_DAYS``, within the bounds of the
    settings page): the server does not start with an invalid one, see :mod:`core.lifespan`. The messages never
    contain a password.

    Returns
    -------
    dict
        The error message by environment variable, empty if all are valid.
    """
    errors = {}
    environments = read_environments()
    for spec in FIELDS:
        locked, current = _environment_value(spec, environments)
        if locked:
            try:
                spec.check_env(current)
            except ValueError as exc:
                errors[spec.env_var] = str(exc)
    return errors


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
    spec = FIELDS_BY_NAME[name]
    return is_set(read_settings(spec.environment), spec.env_field)


def _group_settings(group: str, overrides: dict[str, Any] | None) -> dict[str, Any]:
    specs = tuple(spec for spec in FIELDS if spec.group == group)
    environments = read_environments(specs)
    return {spec.key: resolve(spec, overrides, environments)[0] for spec in specs}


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
        configuration database if its host contains credentials, the username, password and database name of the
        sensor data database that its URL gives, and the username and password of the SMTP server that its URL gives.
    """
    result: dict[str, str] = {}
    for host in HOST_FIELDS:
        for key in host.replaced_parts(value(host.name)):
            result[host.replaces[key]] = host.name
    return result


def warn_ignored_credentials() -> None:
    """
    Warn if a host replaces settings that are set, too: the username or password of the configuration database by
    credentials in its host, the username, password or database name of the sensor data database by its URL, or the
    username or password of the SMTP server by its URL.
    """
    for spec in HOST_FIELDS:
        host = value(spec.name)
        parts = spec.replaced_parts(host)
        ignored = _ignored([spec.replaces[key] for key in parts])
        if ignored:
            logger.warning(
                "The %s (%s) contains the %s. They are used, %s ignored.",
                spec.subject(),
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


def email_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Return the effective settings of the SMTP server.

    Parameters
    ----------
    overrides: dict or None, default=None
        Unsaved values of the settings page, see :func:`resolve`.

    Returns
    -------
    dict
        The keys ``host``, ``port``, ``security`` (``"NONE"``, ``"STARTTLS"`` or ``"SSL"``), ``username``,
        ``password``, ``sender`` (None if not configured) and ``timeout``. ``host``, ``port`` and ``security`` are
        taken from the URL of the SMTP server (see :mod:`service.smtp_url`), the port is the default of the encryption
        if the URL names none. All three are None if no server is set (or the URL is invalid, only possible in
        ``SMTP_HOST``, which stops the server at startup, see :func:`environment_errors`). A user name or a password
        in the URL wins over ``username`` and ``password``.
    """
    config = _group_settings(GROUP_EMAIL, overrides)
    server = _smtp_server(config["host"])
    from_url = {"username": server.username, "password": server.password} if server else {}
    return {
        "host": server.host if server else None,
        "port": server.effective_port if server else None,
        "security": server.security if server else None,
    } | {key: item if from_url.get(key) is None else from_url[key] for key, item in config.items() if key != "host"}


def _smtp_server(url: str | None) -> smtp_url.SmtpServer | None:
    """Parse the URL of the SMTP server. None if it is not set or invalid (stops the server, see environment_errors)."""
    try:
        return smtp_url.parse(url) if url else None
    except ValueError:
        return None


def describe() -> list[dict[str, Any]]:
    """
    Describe every setting for the admin settings page. The values of secrets are never returned.

    Returns
    -------
    list of dict
        One dict per setting with the keys ``name``, ``group``, ``group_label``, ``label``, ``help``, ``placeholder``,
        ``type``, ``min``, ``max``, ``step``, ``choices``, ``value`` (None for secrets), ``default`` (None for
        secrets), ``is_secret``, ``is_set`` (whether the effective value is not empty), ``source`` (``"environment"``,
        ``"ui"`` or ``"default"``), ``locked``, ``overridden_by`` (the host field that replaces the setting, see
        :func:`overridden_fields`, else None), ``env_var`` and ``sent_to`` (the settings naming the server a password
        is sent to, see :data:`PASSWORD_DESTINATIONS`, else None). See the module docstring for an example.
    """
    result = []
    overridden = overridden_fields()
    environments = read_environments()
    for spec in FIELDS:
        current, source = resolve(spec, environments=environments)
        default = spec.settings_dict.get(spec.key, spec.default)
        destinations = PASSWORD_DESTINATIONS.get(spec.name)
        result.append(
            {
                "name": spec.name,
                "group": spec.group,
                "group_label": GROUP_LABELS[spec.group],
                "label": spec.label,
                "help": spec.help_text,
                "placeholder": spec.placeholder,
                **spec.input_options(),
                "value": None if spec.is_secret else spec.display(current),
                "default": None if spec.is_secret else spec.display(default),
                "is_secret": spec.is_secret,
                "is_set": current not in (None, "", []),
                "source": source,
                "locked": source == "environment",
                "overridden_by": overridden.get(spec.name),
                "env_var": spec.env_var,
                "sent_to": list(destinations) if destinations else None,
            }
        )
    return result
