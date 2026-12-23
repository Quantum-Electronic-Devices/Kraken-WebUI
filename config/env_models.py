"""
The settings of the web interface that are read from the environment, as groups of pydantic-settings models.

The variables are read by :mod:`config.settings_sources`:

* A variable set to a non-empty value wins over the ``.env`` file next to ``manage.py``, which wins over the default.
* A secret can be passed as a file, following the Docker secrets convention: ``NAME_FILE`` names the file, e.g.
  ``CONFIG_DATABASE_PASSWORD_FILE=/run/secrets/db_password``. A line break at its end is dropped. A file that cannot
  be read is ignored with a warning, and ``NAME`` or the default is used instead.
* An empty variable (or an empty secret file) means "not set".

A line break at the end of a value is dropped (as of a value pasted from a secret file), and an optional value that is
empty then is None.

:func:`load_environment` reads all groups once, when the settings of Django are loaded, and stops with a message naming
the invalid variables, without their values. Nothing is read again while the server runs: a change of ``.env`` or of a
secret file takes effect with the next start, for all settings alike (``python manage.py serve --reload`` restarts the
server when ``.env`` changes). :func:`startup_settings` returns a group as it was read, e.g. for
:mod:`service.effective`, which locks the settings given here (:func:`config.settings_sources.is_set`) on the admin
settings page.
"""

import logging
import zoneinfo
from collections.abc import Collection
from pathlib import Path
from typing import Annotated, Any, TypeVar

from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import NoDecode, SettingsConfigDict

from config.settings_sources import EnvSettings, SettingsError, load_settings
from core.logformat import LevelPrefixFormatter
from core.urlprefix import url_prefix

BASE_DIR = Path(__file__).resolve().parent.parent
# The optional file with variables, next to manage.py
ENV_FILE = BASE_DIR / ".env"

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

logger = logging.getLogger(__name__)


def _split_list(value: Any) -> Any:
    """Split a comma-separated list, without the spaces around the items and without empty items."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# A comma-separated list in a variable, e.g. "a, b,c" (not JSON, as pydantic-settings expects by default)
CommaSeparated = Annotated[list[str], NoDecode]
# A port a server can listen on. 0 would let the system pick a port that the health check does not know.
Port = Annotated[int, Field(ge=1, le=65535)]


class KrakenSettings(EnvSettings):
    """
    The base of the settings of the web interface: the ``.env`` file is the one next to ``manage.py``, not the one in
    the working directory, and a line break at the end of a value is dropped.
    """

    model_config = SettingsConfigDict(env_file=ENV_FILE)

    @field_validator("*", mode="before")
    @classmethod
    def strip_line_break(cls, value: Any, info: ValidationInfo) -> Any:
        """Drop a line break at the end of a value. An optional value that is empty then is None."""
        if not isinstance(value, str):
            return value
        value = value.rstrip("\r\n")
        if not value and info.field_name is not None and cls.__pydantic_fields__[info.field_name].default is None:
            return None
        return value


class DjangoSettings(KrakenSettings):
    """The web interface itself: the settings that can only be set in the environment and take effect at startup."""

    django_debug: bool = False
    # Signs the sessions. Without it, a random key is used, which logs out all users at every restart.
    django_secret_key: SecretStr | None = None
    # Earlier keys: what they signed stays valid after a change of the key, until they are removed here
    django_secret_key_fallbacks: Annotated[list[SecretStr], NoDecode] = []
    django_allowed_hosts: CommaSeparated = ["localhost", "127.0.0.1"]
    django_csrf_trusted_origins: CommaSeparated = []
    # The sub-path the web interface is served from behind a reverse proxy, see core.urlprefix
    kraken_url_prefix: str = ""
    django_database_path: Path = BASE_DIR / "data" / "webui.sqlite3"
    # None: only via HTTPS unless debug mode is on
    django_secure_cookies: bool | None = None
    # The address of the web interface as the users open it, for the links in emails
    kraken_base_url: str | None = None
    tz: str = "UTC"
    # The largest backup file that can be restored, in MB, see core.bodylimit
    kraken_restore_max_mb: Annotated[int, Field(ge=1, le=1024)] = 20
    # Set by "python manage.py serve --reload", see core.management.commands.serve
    kraken_serve_reload: bool = False

    @field_validator(
        "django_allowed_hosts", "django_csrf_trusted_origins", "django_secret_key_fallbacks", mode="before"
    )
    @classmethod
    def split_lists(cls, value: Any) -> Any:
        """Split the comma-separated lists."""
        return _split_list(value)

    @field_validator("tz")
    @classmethod
    def validate_time_zone(cls, value: str) -> str:
        """A time zone of the IANA database, e.g. ``Europe/Berlin``: Django takes no other (``TIME_ZONE``)."""
        try:
            zoneinfo.ZoneInfo(value)
        except (KeyError, ValueError, OSError):  # Unknown, no name of a time zone at all, or a directory of them
            raise ValueError("Must be the name of a time zone, e.g. Europe/Berlin.") from None
        return value

    @field_validator("kraken_url_prefix")
    @classmethod
    def normalize_url_prefix(cls, value: str) -> str:
        """One leading slash and no trailing slash, see :func:`core.urlprefix.url_prefix`."""
        return url_prefix(value)


class ConfigDatabaseSettings(KrakenSettings):
    """The configuration database (MongoDB) of the Kraken sensor daemon. The same variables as the daemon."""

    model_config = SettingsConfigDict(env_prefix="CONFIG_DATABASE_")

    host: str = "mongodb://localhost:27017"
    user: str | None = None
    password: SecretStr | None = None
    # The admin settings page can override it, unless it is set here
    name: str = "sensor_config"
    # Server selection timeout in seconds
    timeout: float = 2.0


class DataDatabaseSettings(KrakenSettings):
    """The sensor data database (PostgreSQL). Without a host, sensors cannot be configured to store their data."""

    model_config = SettingsConfigDict(env_prefix="DATABASE_")

    # hostname[:port] or a URL, see service.postgres
    host: str | None = None
    user: str | None = None
    password: SecretStr | None = None
    name: str = "sensors"
    # Timeout of the connection and of every statement in seconds
    timeout: float = 5.0


class MqttSettings(KrakenSettings):
    """The MQTT broker the Kraken sensor daemon publishes to. The same variables as the daemon."""

    model_config = SettingsConfigDict(env_prefix="MQTT_")

    # host[:port], comma-separated
    host: str = "localhost"
    client_user: str | None = None
    client_password: SecretStr | None = None
    # The daemon publishes to the topic configured per sensor, so by default everything is subscribed. Empty entries
    # (e.g. of a trailing comma) are dropped, like on the settings page.
    subscribe_topics: CommaSeparated = ["#"]
    # For testing only: accept any certificate of the brokers. It cannot be set on the settings page.
    tls_insecure: bool = False

    @field_validator("subscribe_topics", mode="before")
    @classmethod
    def split_topics(cls, value: Any) -> Any:
        """Split the comma-separated topics."""
        return _split_list(value)


class RealtimeSettings(KrakenSettings):
    """The live data."""

    model_config = SettingsConfigDict(env_prefix="REALTIME_")

    # Number of data points kept per channel, so that a freshly opened plot is not empty
    history_size: int = 1000


class EmailSettings(KrakenSettings):
    """The SMTP server that sends the emails, see service.mail."""

    # A URL whose scheme selects the encryption, see service.smtp_url
    smtp_host: str | None = None
    smtp_host_user: str | None = None
    smtp_host_password: SecretStr | None = None
    # e.g. "Kraken <kraken@example.com>"
    smtp_from: str | None = None
    smtp_timeout: float = 10.0


class WebSettings(KrakenSettings):
    """The settings of the web interface that the admin settings page can override."""

    # Lifetime of a login with "keep me signed in"
    django_session_days: int = 14
    log_level: str = "INFO"

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        """One of :data:`LOG_LEVELS`, in any case."""
        level = value.strip().upper()
        if level not in LOG_LEVELS:
            raise ValueError(f"Must be one of {', '.join(LOG_LEVELS)}.")
        return level


class ServerSettings(KrakenSettings):
    """
    The server: uvicorn, started by ``python manage.py serve`` (see core.management.commands.serve) or directly, as in
    the Docker image. Started directly, uvicorn reads the variables itself, from the environment only; they are
    validated here all the same, so that an invalid port is reported like any other invalid setting.
    """

    uvicorn_host: str = "127.0.0.1"
    uvicorn_port: Port = 8000
    # The reverse proxies whose X-Forwarded-* headers are trusted. None: the default of uvicorn
    forwarded_allow_ips: str | None = None


# The settings read when the settings of Django are loaded, see load_environment()
SETTINGS = (
    DjangoSettings,
    ConfigDatabaseSettings,
    DataDatabaseSettings,
    MqttSettings,
    RealtimeSettings,
    EmailSettings,
    WebSettings,
    ServerSettings,
)


# The settings as load_environment() read them, by model
_startup: dict[type[KrakenSettings], KrakenSettings] = {}

KrakenSettingsT = TypeVar("KrakenSettingsT", bound=KrakenSettings)


def load_environment() -> tuple[Any, ...]:
    """
    Read the settings of :data:`SETTINGS` and keep them for :func:`startup_settings`. Stop the program if one is
    invalid.

    Returns
    -------
    tuple
        The settings, in the order of :data:`SETTINGS`.

    Raises
    ------
    SystemExit
        With the code 1, if a setting is invalid, after logging the variables and the errors, without their values.
    """
    try:
        loaded = load_settings(*SETTINGS)
    except SettingsError as exc:
        # The logging is not set up yet: the message gets the format of the log of the application
        handler = logging.StreamHandler()
        handler.setFormatter(LevelPrefixFormatter())
        logger.addHandler(handler)
        try:
            logger.error("%s", exc)
        finally:
            logger.removeHandler(handler)
        raise SystemExit(1) from None
    _startup.update(zip(SETTINGS, loaded))
    return loaded


def startup_settings(model: type[KrakenSettingsT]) -> KrakenSettingsT:
    """
    Return a group of settings as it was read when the server started, see :func:`load_environment`. The environment,
    ``.env`` and the secret files are not read again, so all users of a setting see the same value until the next
    start.

    Parameters
    ----------
    model: type of KrakenSettings
        One of :data:`SETTINGS`.

    Returns
    -------
    KrakenSettings
        The settings of the group.
    """
    loaded = _startup[model]
    assert isinstance(loaded, model)
    return loaded


def secret(value: SecretStr | None) -> str | None:
    """Return the value of a secret, None if it is not set."""
    return None if value is None else value.get_secret_value()


def variable_source(name: str, environment: Collection[str]) -> str:
    """
    Tell where a variable that is set comes from: the environment of the process, or the ``.env`` file.

    Parameters
    ----------
    name: str
        The name of the environment variable.
    environment: Collection of str
        The names of the variables of the environment of the process (see ``config/settings.py``).

    Returns
    -------
    str
        ``"the environment, which wins over .env"`` if ``name`` or ``{name}_FILE`` is set in the environment,
        otherwise ``".env"``.
    """
    if name in environment or f"{name}_FILE" in environment:
        return "the environment, which wins over .env"
    return ".env"
