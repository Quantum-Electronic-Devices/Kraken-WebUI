"""
The effective connection settings: environment, admin settings page or built-in default.

Every setting is resolved in this order:

1. An environment variable set explicitly to a non-empty value, or its ``_FILE`` secret (Docker secrets convention),
   wins. The field is *locked*: it cannot be changed on the admin settings page.
2. Otherwise the value stored on the admin settings page (:class:`service.models.ServiceSettings`), if set.
3. Otherwise the built-in default, i.e. ``settings.KRAKEN_CONFIG_DATABASE`` / ``settings.KRAKEN_MQTT``. As no
   environment variable is set at this point, these dicts hold the defaults (tests override them with
   ``override_settings``).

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

from config.env import env_is_set, load_secret

if TYPE_CHECKING:
    from service.models import ServiceSettings

logger = logging.getLogger(__name__)

Source = Literal["environment", "ui", "default"]

GROUP_CONFIG_DB = "config_db"
GROUP_MQTT = "mqtt"
GROUPS = (GROUP_CONFIG_DB, GROUP_MQTT)


def _optional_str(text: str) -> str | None:
    return text or None


def _split_list(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _join_list(items: Any) -> Any:
    return ",".join(items) if isinstance(items, list) else items


def _identity(obj: Any) -> Any:
    return obj


@dataclass(frozen=True)
class FieldSpec:  # pylint: disable=too-many-instance-attributes
    """
    A setting that can be overridden on the admin settings page.

    Parameters
    ----------
    name: str
        The field of :class:`service.models.ServiceSettings`.
    group: str
        ``"config_db"`` or ``"mqtt"``.
    label: str
        A human readable label.
    env_var: str
        The environment variable that locks the setting.
    key: str
        The key in ``settings.KRAKEN_CONFIG_DATABASE`` or ``settings.KRAKEN_MQTT``.
    default: Any
        The built-in default, used if the key is missing in the settings dict.
    parse_env: callable
        Converts the value of the environment variable to the value of the settings dict.
    from_ui: callable
        Converts the stored value to the value of the settings dict.
    display: callable
        Converts the value of the settings dict to the representation shown and edited on the settings page.
    is_secret: bool
        Secrets are write-only: their value is never returned.
    """

    name: str
    group: str
    label: str
    env_var: str
    key: str
    default: Any
    parse_env: Callable[[str], Any] = _identity
    from_ui: Callable[[Any], Any] = _identity
    display: Callable[[Any], Any] = _identity
    is_secret: bool = False

    @property
    def settings_dict(self) -> dict[str, Any]:
        """Return the settings dict of the group, the environment/default layer."""
        return settings.KRAKEN_CONFIG_DATABASE if self.group == GROUP_CONFIG_DB else settings.KRAKEN_MQTT


FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("config_db_host", GROUP_CONFIG_DB, "Host", "SENSORS_DATABASE_HOST", "host", "mongodb://localhost:27017"),
    FieldSpec(
        "config_db_username", GROUP_CONFIG_DB, "Username", "SENSORS_DATABASE_USERNAME", "username", None, _optional_str
    ),
    FieldSpec(
        "config_db_password",
        GROUP_CONFIG_DB,
        "Password",
        "SENSORS_DATABASE_PASSWORD",
        "password",
        None,
        _optional_str,
        is_secret=True,
    ),
    FieldSpec("config_db_name", GROUP_CONFIG_DB, "Database name", "SENSORS_DATABASE_NAME", "database", "sensor_config"),
    FieldSpec("config_db_timeout", GROUP_CONFIG_DB, "Timeout (s)", "SENSORS_DATABASE_TIMEOUT", "timeout", 2.0, float),
    FieldSpec("mqtt_hosts", GROUP_MQTT, "Brokers", "MQTT_HOST", "hosts", "localhost"),
    FieldSpec("mqtt_username", GROUP_MQTT, "Username", "MQTT_CLIENT_USER", "username", None, _optional_str),
    FieldSpec(
        "mqtt_password", GROUP_MQTT, "Password", "MQTT_CLIENT_PASSWORD", "password", None, _optional_str, is_secret=True
    ),
    FieldSpec(
        "mqtt_topics",
        GROUP_MQTT,
        "Subscribed topics",
        "MQTT_SUBSCRIBE_TOPICS",
        "topics",
        ["#"],
        _split_list,
        _split_list,
        _join_list,
    ),
    FieldSpec("realtime_history_size", GROUP_MQTT, "History size", "REALTIME_HISTORY_SIZE", "history_size", 1000, int),
)
FIELDS_BY_NAME: dict[str, FieldSpec] = {spec.name: spec for spec in FIELDS}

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
    if env_is_set(spec.env_var):
        return spec.parse_env(load_secret(spec.env_var) or ""), "environment"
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
    return env_is_set(FIELDS_BY_NAME[name].env_var)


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
        One dict per setting with the keys ``name``, ``group``, ``label``, ``value`` (None for secrets),
        ``default`` (None for secrets), ``is_secret``, ``is_set`` (whether the effective value is not empty),
        ``source`` (``"environment"``, ``"ui"`` or ``"default"``), ``locked`` and ``env_var``.
    """
    result = []
    for spec in FIELDS:
        current, source = resolve(spec)
        default = spec.settings_dict.get(spec.key, spec.default)
        result.append(
            {
                "name": spec.name,
                "group": spec.group,
                "label": spec.label,
                "value": None if spec.is_secret else spec.display(current),
                "default": None if spec.is_secret else spec.display(default),
                "is_secret": spec.is_secret,
                "is_set": current not in (None, "", []),
                "source": source,
                "locked": source == "environment",
                "env_var": spec.env_var,
            }
        )
    return result
