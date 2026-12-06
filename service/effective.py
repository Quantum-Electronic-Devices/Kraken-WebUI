"""
The effective connection settings: environment, admin settings page or built-in default.

Every setting is resolved in this order:

1. An environment variable set explicitly to a non-empty value, or its ``_FILE`` secret (Docker secrets convention),
   wins. The field is *locked*: it cannot be changed on the admin settings page.
2. Otherwise the value stored on the admin settings page (:class:`service.models.ServiceSettings`), if set.
3. Otherwise the built-in default, i.e. ``settings.KRAKEN_CONFIG_DATABASE`` / ``settings.KRAKEN_DATA_DATABASE`` /
   ``settings.KRAKEN_MQTT`` / ``settings.KRAKEN_WEB``. As no environment variable is set at this point, these dicts
   hold the defaults (tests override them with ``override_settings``).

The settings are grouped: ``config_db`` (the sensor configuration database), ``data_db`` (the sensor data database
of the database logger), ``mqtt`` (the MQTT broker and the live data) and ``web`` (the web interface itself: session
length and log level).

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
:mod:`service.validation`.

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
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from django.conf import settings
from django.db import DatabaseError, connections

from config.env import env, is_set, optional_text, text
from service import mongo_uri, postgres

if TYPE_CHECKING:
    from service.models import ServiceSettings

logger = logging.getLogger(__name__)

Source = Literal["environment", "ui", "default"]
Kind = Literal["string", "integer", "number", "choice"]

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


def _identity(obj: Any) -> Any:
    return obj


def _upper(raw: str) -> str:
    return raw.strip().upper()


@dataclass(frozen=True)
class FieldSpec:  # pylint: disable=too-many-instance-attributes
    """
    A setting that can be overridden on the admin settings page.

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
    env_cast: Any
        The django-environ cast that parses the environment variable into the value of the settings dict, e.g.
        ``int``, ``float`` or ``[str.strip]`` for a comma separated list.
    from_ui: callable
        Converts the stored value to the value of the settings dict.
    display: callable
        Converts the value of the settings dict to the representation shown and edited on the settings page.
    is_secret: bool
        Secrets are write-only: their value is never returned.
    kind: str
        How the value is edited: ``"string"``, ``"integer"``, ``"number"`` or ``"choice"``.
    min_value, max_value: int or float or None
        The inclusive bounds of a numeric setting.
    choices: tuple of str or None
        The allowed values of a choice setting.
    help_text: str or None
        An explanation shown on the settings page.
    """

    name: str
    group: str
    label: str
    env_var: str
    key: str
    default: Any
    env_cast: Any = text
    from_ui: Callable[[Any], Any] = _identity
    display: Callable[[Any], Any] = _identity
    is_secret: bool = False
    kind: Kind = "string"
    min_value: int | float | None = None
    max_value: int | float | None = None
    choices: tuple[str, ...] | None = None
    help_text: str | None = None

    @property
    def settings_dict(self) -> dict[str, Any]:
        """Return the settings dict of the group, the environment/default layer."""
        result: dict[str, Any] = getattr(settings, GROUP_SETTINGS[self.group])
        return result

    @property
    def step(self) -> int | None:
        """Return the step of a numeric input: 1 for integers, None (any value) otherwise."""
        return 1 if self.kind == "integer" else None


def _host_from_env(raw: str) -> str:
    """Parse the host from the environment, percent-encoding special characters of the credentials."""
    return mongo_uri.encode_credentials(text(raw))


def _data_host_from_env(raw: str) -> str | None:
    """Parse the host of the sensor data database from the environment, like :func:`_host_from_env`."""
    host = optional_text(raw)
    return None if host is None else postgres.encode_credentials(host)


FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "config_db_host",
        GROUP_CONFIG_DB,
        "Host",
        "SENSORS_DATABASE_HOST",
        "host",
        "mongodb://localhost:27017",
        env_cast=_host_from_env,
        from_ui=mongo_uri.encode_credentials,
        display=mongo_uri.mask,
    ),
    FieldSpec(
        "config_db_username", GROUP_CONFIG_DB, "Username", "SENSORS_DATABASE_USERNAME", "username", None, optional_text
    ),
    FieldSpec(
        "config_db_password",
        GROUP_CONFIG_DB,
        "Password",
        "SENSORS_DATABASE_PASSWORD",
        "password",
        None,
        optional_text,
        is_secret=True,
    ),
    FieldSpec("config_db_name", GROUP_CONFIG_DB, "Database name", "SENSORS_DATABASE_NAME", "database", "sensor_config"),
    FieldSpec(
        "config_db_timeout",
        GROUP_CONFIG_DB,
        "Timeout (s)",
        "SENSORS_DATABASE_TIMEOUT",
        "timeout",
        2.0,
        float,
        kind="number",
        min_value=0.1,
        max_value=60.0,
        help_text="Server selection timeout of the configuration database in seconds.",
    ),
    FieldSpec(
        "data_db_host",
        GROUP_DATA_DB,
        "Host",
        "DATABASE_HOST",
        "host",
        None,
        _data_host_from_env,
        from_ui=postgres.encode_credentials,
        display=postgres.mask,
        help_text="Hostname[:port] or URL postgres://user:password@host:port/dbname.",
    ),
    FieldSpec("data_db_username", GROUP_DATA_DB, "Username", "DATABASE_USER", "username", None, optional_text),
    FieldSpec(
        "data_db_password",
        GROUP_DATA_DB,
        "Password",
        "DATABASE_PASSWORD",
        "password",
        None,
        optional_text,
        is_secret=True,
    ),
    FieldSpec("data_db_name", GROUP_DATA_DB, "Database name", "DATABASE_NAME", "database", "sensors"),
    FieldSpec(
        "data_db_timeout",
        GROUP_DATA_DB,
        "Timeout (s)",
        "DATABASE_TIMEOUT",
        "timeout",
        5.0,
        float,
        kind="number",
        min_value=1.0,
        max_value=60.0,
        help_text="Timeout of the connection and of every statement in seconds.",
    ),
    FieldSpec("mqtt_hosts", GROUP_MQTT, "Brokers", "MQTT_HOST", "hosts", "localhost"),
    FieldSpec("mqtt_username", GROUP_MQTT, "Username", "MQTT_CLIENT_USER", "username", None, optional_text),
    FieldSpec(
        "mqtt_password", GROUP_MQTT, "Password", "MQTT_CLIENT_PASSWORD", "password", None, optional_text, is_secret=True
    ),
    FieldSpec(
        "mqtt_topics",
        GROUP_MQTT,
        "Subscribed topics",
        "MQTT_SUBSCRIBE_TOPICS",
        "topics",
        ["#"],
        [str.strip],
        _split_list,
        _join_list,
    ),
    FieldSpec(
        "realtime_history_size",
        GROUP_MQTT,
        "History size",
        "REALTIME_HISTORY_SIZE",
        "history_size",
        1000,
        int,
        kind="integer",
        min_value=1,
        max_value=100_000,
        help_text="Number of data points kept in memory per channel.",
    ),
    FieldSpec(
        "session_days",
        GROUP_WEB,
        "Session length (days)",
        "DJANGO_SESSION_DAYS",
        "session_days",
        14,
        int,
        kind="integer",
        min_value=1,
        max_value=365,
        help_text=(
            'How long a login with "keep me signed in" lasts. Applies to future logins; existing sessions keep '
            "their expiry. Without the box, the session ends when the browser is closed."
        ),
    ),
    FieldSpec(
        "log_level",
        GROUP_WEB,
        "Log level",
        "LOG_LEVEL",
        "log_level",
        "INFO",
        _upper,
        kind="choice",
        choices=LOG_LEVELS,
        help_text="Minimum level of the messages written to the log. Takes effect immediately.",
    ),
)
FIELDS_BY_NAME: dict[str, FieldSpec] = {spec.name: spec for spec in FIELDS}
# The settings replaced by credentials in the host of the configuration database.
HOST_FIELD = "config_db_host"
CREDENTIAL_FIELDS = ("config_db_username", "config_db_password")
# The settings replaced by the parts of a URL in the host of the sensor data database, by key of the settings dict
# (see service.postgres.url_parts).
DATA_HOST_FIELD = "data_db_host"
DATA_URL_FIELDS = {"username": "data_db_username", "password": "data_db_password", "database": "data_db_name"}
PART_LABELS = {"username": "user name", "password": "password", "database": "database name"}

_cache: dict[str, Any] | None = None  # pylint: disable=invalid-name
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


def _query() -> dict[str, Any] | None:
    """Read the stored values from the database. None if the database cannot be read (e.g. before ``migrate``)."""
    from service.models import ServiceSettings  # pylint: disable=import-outside-toplevel

    try:
        instance = ServiceSettings.objects.filter(pk=1).first()
    except DatabaseError as exc:
        logger.debug("Cannot read the service settings, using the environment and defaults: %s", exc)
        return None
    return {} if instance is None else values_of(instance)


def _query_in_thread() -> dict[str, Any] | None:
    """Run :func:`_query` in this (helper) thread and close the database connection of the thread afterwards."""
    try:
        return _query()
    finally:
        connections.close_all()


def _load() -> dict[str, Any] | None:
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
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        if _cache is not None:
            return _cache
    values = _load()
    if values is None:
        return {}
    with _cache_lock:
        if _cache is None:  # A concurrent save may have stored newer values in the meantime
            _cache = values
        return _cache


def store(instance: "ServiceSettings") -> None:
    """
    Replace the cached values with those of the saved settings.

    Parameters
    ----------
    instance: ServiceSettings
        The settings just saved.
    """
    global _cache  # pylint: disable=global-statement
    with _cache_lock:
        _cache = values_of(instance)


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
        return env(spec.env_var, cast=spec.env_cast), "environment"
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
    if mongo_uri.credentials(value(HOST_FIELD)) is not None:
        result |= dict.fromkeys(CREDENTIAL_FIELDS, HOST_FIELD)
    for key in postgres.url_parts(value(DATA_HOST_FIELD)):
        result[DATA_URL_FIELDS[key]] = DATA_HOST_FIELD
    return result


def warn_ignored_credentials() -> None:
    """
    Warn if a host replaces settings that are set, too: the username or password of the configuration database by
    credentials in its host, or the username, password or database name of the sensor data database by its URL.
    """
    host = value(HOST_FIELD)
    ignored = None if mongo_uri.credentials(host) is None else _ignored(list(CREDENTIAL_FIELDS))
    if ignored:
        logger.warning(
            "The host of the configuration database (%s) contains credentials. They are used, %s ignored.",
            mongo_uri.mask(host),
            ignored,
        )
    data_host = value(DATA_HOST_FIELD)
    parts = postgres.url_parts(data_host)
    ignored = _ignored([name for key, name in DATA_URL_FIELDS.items() if key in parts])
    if ignored:
        logger.warning(
            "The URL of the sensor data database (%s) contains the %s. They are used, %s ignored.",
            postgres.mask(data_host),
            _join([PART_LABELS[key] for key in DATA_URL_FIELDS if key in parts]),
            ignored,
        )


def data_database_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    Return the effective settings of the sensor data database (PostgreSQL) of the database logger.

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
                "type": spec.kind,
                "min": spec.min_value,
                "max": spec.max_value,
                "step": spec.step,
                "choices": None if spec.choices is None else list(spec.choices),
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
