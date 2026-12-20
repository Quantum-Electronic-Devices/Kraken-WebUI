"""
The connection settings of the admin settings page: the hosts, :data:`FIELDS` and :data:`PASSWORD_DESTINATIONS`.

A host is a URL that may contain credentials, see :class:`HostField`. The other kinds of fields are defined in
:mod:`service.fields`; the effective values are resolved by :mod:`service.effective`.
"""

from dataclasses import dataclass
from typing import Any, ClassVar

from config.env_models import (
    LOG_LEVELS,
    ConfigDatabaseSettings,
    DataDatabaseSettings,
    EmailSettings,
    MqttSettings,
    RealtimeSettings,
    WebSettings,
)
from service import mongo_uri, postgres, smtp_url
from service.fields import (
    GROUP_CONFIG_DB,
    GROUP_DATA_DB,
    GROUP_EMAIL,
    GROUP_LABELS,
    GROUP_MQTT,
    GROUP_WEB,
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
                # The current host gives the password back. service.effective imports this module: imported late
                from service.effective import resolve  # pylint: disable=import-outside-toplevel,cyclic-import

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

# The settings that name the server a password is sent to, by the name of the password, see :mod:`service.effective`.
PASSWORD_DESTINATIONS: dict[str, tuple[str, ...]] = {
    "config_db_password": ("config_db_host",),
    "data_db_password": ("data_db_host",),
    "mqtt_password": ("mqtt_hosts",),
    "email_password": ("email_host",),
}


def _smtp_server(url: str | None) -> smtp_url.SmtpServer | None:
    """Parse the URL of the SMTP server. None if it is not set or invalid (stops the server, see environment_errors)."""
    try:
        return smtp_url.parse(url) if url else None
    except ValueError:
        return None
