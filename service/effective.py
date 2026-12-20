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
:mod:`service.fields`, the settings themselves (:data:`FIELDS`) in :mod:`service.settings_fields`.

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

The bounds are the ones enforced by :meth:`FieldSpec.clean`.

A host may be a URL with credentials: ``mongodb://user:password@host`` (:mod:`service.mongo_uri`),
``postgres://user:password@host:port/dbname`` (:mod:`service.postgres`) and ``smtp+ssl://user:password@host:port``
(:mod:`service.smtp_url`). Each part the URL gives replaces its separate setting, which is described with
``"overridden_by": "<name of the host field>"``; the credentials of a MongoDB URI replace both the username and the
password, as pymongo accepts only one source. A password in a host is never returned: it is described as ``********``.

A password is only sent to the server it was stored for. The settings that name that server are listed in
:data:`PASSWORD_DESTINATIONS` (``"sent_to"`` of the password): changing one of them, also for a connection test,
requires the current password or a new one (see :func:`service.validation.clean_values`). The entered password is only
compared with the current one, never stored.

The values of the settings page are cached in the process, see :mod:`service.stored`. If the database cannot be read
(e.g. before ``migrate``), the environment and the defaults are used.
"""

import logging
from typing import Any, Literal

from config.env_models import KrakenSettings
from config.settings_sources import is_set, read_settings
from service import mongo_uri
from service.fields import (  # pylint: disable=unused-import  # GROUPS and CONNECTION_GROUPS: effective.<name>
    CONNECTION_GROUPS,
    GROUP_CONFIG_DB,
    GROUP_DATA_DB,
    GROUP_EMAIL,
    GROUP_LABELS,
    GROUP_MQTT,
    GROUP_WEB,
    GROUPS,
    FieldSpec,
)
from service.settings_fields import (  # pylint: disable=unused-import  # HostField: effective.<name>
    FIELDS,
    FIELDS_BY_NAME,
    HOST_FIELDS,
    PASSWORD_DESTINATIONS,
    HostField,
    _smtp_server,
)
from service.stored import (  # pylint: disable=unused-import  # the cache of the stored values: effective.<name>
    change_of,
    invalidate,
    last_change,
    store,
    ui_values,
)

logger = logging.getLogger(__name__)

Source = Literal["environment", "ui", "default"]
Environments = dict[type[KrakenSettings], KrakenSettings]


def read_environments(specs: tuple[FieldSpec, ...] = FIELDS) -> Environments:
    """
    Read the environment of the settings: each model of :mod:`config.env_models` once, so that a group of settings is
    read at the same time, and each secret file once.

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
    Return the effective value of the setting `name`, e.g. ``"realtime_history_size"``, in the format of the settings
    dict.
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
    Return the credential options of the MongoDB client of the configuration database. Credentials in the host URI
    win: passing the separate username and password as well would conflict in pymongo.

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
        The name of the host field by the name of each setting it replaces, see :attr:`HostField.replaces`.
    """
    result: dict[str, str] = {}
    for host in HOST_FIELDS:
        for key in host.replaced_parts(value(host.name)):
            result[host.replaces[key]] = host.name
    return result


def warn_ignored_credentials() -> None:
    """
    Warn if a host replaces settings that are set, too, see :func:`overridden_fields`.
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


def describe() -> list[dict[str, Any]]:
    """
    Describe every setting for the admin settings page. The values of secrets are never returned.

    Returns
    -------
    list of dict
        One dict per setting, see the example in the module docstring.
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
