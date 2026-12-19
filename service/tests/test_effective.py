"""Tests of the effective settings: precedence, cache, fallback and validation."""

import os
import tempfile
import threading
from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import OperationalError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from service import effective
from service.context_processors import user_role
from service.models import ServiceSettings
from service.roles import role_of, set_role
from service.tests.helpers import (
    DEFAULT_CONFIG_DATABASE,
    DEFAULT_DATA_DATABASE,
    DEFAULT_EMAIL,
    DEFAULT_MQTT,
    DEFAULT_WEB,
    isolate_settings,
)
from service.validation import InvalidValuesError, LockedFieldsError, clean_values

# field: (environment value, parsed environment value, stored value, effective stored value, default)
MATRIX = {
    "config_db_host": ("mongodb://env:27017", "mongodb://env:27017", "mongodb://ui:27017", "mongodb://ui:27017", None),
    "config_db_username": ("env-user", "env-user", "ui-user", "ui-user", None),
    "config_db_password": ("env-pw", "env-pw", "ui-pw", "ui-pw", None),
    "config_db_name": ("env_db", "env_db", "ui_db", "ui_db", None),
    "config_db_timeout": ("3.5", 3.5, 4.5, 4.5, None),
    "data_db_host": ("env-pg:5433", "env-pg:5433", "ui-pg", "ui-pg", None),
    "data_db_username": ("env-user", "env-user", "ui-user", "ui-user", None),
    "data_db_password": ("env-pw", "env-pw", "ui-pw", "ui-pw", None),
    "data_db_name": ("env_db", "env_db", "ui_db", "ui_db", None),
    "data_db_timeout": ("7.5", 7.5, 8.5, 8.5, None),
    "mqtt_hosts": ("env-broker:1884", "env-broker:1884", "ui-broker", "ui-broker", None),
    "mqtt_username": ("env-user", "env-user", "ui-user", "ui-user", None),
    "mqtt_password": ("env-pw", "env-pw", "ui-pw", "ui-pw", None),
    "mqtt_topics": ("a/#, b", ["a/#", "b"], "c/+,d", ["c/+", "d"], None),
    "realtime_history_size": ("50", 50, 60, 60, None),
    "email_host": (
        "smtp+ssl://env.example.com",
        "smtp+ssl://env.example.com",
        "smtp://ui.example.com",
        "smtp://ui.example.com",
        None,
    ),
    "email_username": ("env-mailer", "env-mailer", "ui-mailer", "ui-mailer", None),
    "email_password": ("env-mail-pw", "env-mail-pw", "ui-mail-pw", "ui-mail-pw", None),
    "email_from": ("Kraken <env@example.com>", "Kraken <env@example.com>", "ui@example.com", "ui@example.com", None),
    "email_timeout": ("3", 3.0, 7.5, 7.5, None),
    "session_days": ("30", 30, 7, 7, None),
    "log_level": (" debug ", "DEBUG", "WARNING", "WARNING", None),
}
MASKED = "mongodb://kraken:********@db:27017/sensors"
DEFAULTS = {
    "config_db_host": "mongodb://default:27017",
    "config_db_username": None,
    "config_db_password": None,
    "config_db_name": "sensor_config",
    "config_db_timeout": 2.0,
    "data_db_host": None,
    "data_db_username": None,
    "data_db_password": None,
    "data_db_name": "sensors",
    "data_db_timeout": 5.0,
    "mqtt_hosts": "default-broker",
    "mqtt_username": None,
    "mqtt_password": None,
    "mqtt_topics": ["#"],
    "realtime_history_size": 1000,
    "email_host": None,
    "email_username": None,
    "email_password": None,
    "email_from": None,
    "email_timeout": 10.0,
    "session_days": 14,
    "log_level": "INFO",
}


@override_settings(
    KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE,
    KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE,
    KRAKEN_MQTT=DEFAULT_MQTT,
    KRAKEN_WEB=DEFAULT_WEB,
    KRAKEN_EMAIL=DEFAULT_EMAIL,
)
class PrecedenceTests(TestCase):
    """Environment > settings page > default, for every field."""

    def setUp(self):
        isolate_settings(self)

    def store(self, **values):
        """Store values on the settings page."""
        instance = ServiceSettings.load()
        for name, value in values.items():
            setattr(instance, name, value)
        instance.save()

    def test_fields_are_complete(self):
        """The matrix covers all fields and the model has a field for each."""
        self.assertEqual(set(MATRIX), set(effective.FIELDS_BY_NAME))
        for name in MATRIX:
            ServiceSettings._meta.get_field(name)  # pylint: disable=protected-access

    def test_default(self):
        """Without environment and settings page, the settings dicts are used."""
        for name, expected in DEFAULTS.items():
            self.assertEqual(effective.resolve(effective.FIELDS_BY_NAME[name]), (expected, "default"), name)
            self.assertFalse(effective.is_locked(name))

    def test_settings_page(self):
        """Values of the settings page replace the defaults."""
        self.store(**{name: row[2] for name, row in MATRIX.items()})
        for name, row in MATRIX.items():
            self.assertEqual(effective.resolve(effective.FIELDS_BY_NAME[name]), (row[3], "ui"), name)

    def test_environment_wins(self):
        """An environment variable wins over the settings page and locks the field."""
        self.store(**{name: row[2] for name, row in MATRIX.items()})
        for name, row in MATRIX.items():
            spec = effective.FIELDS_BY_NAME[name]
            with mock.patch.dict(os.environ, {spec.env_var: row[0]}):
                self.assertEqual(effective.resolve(spec), (row[1], "environment"), name)
                self.assertTrue(effective.is_locked(name))
            self.assertEqual(effective.resolve(spec)[1], "ui", name)

    def test_secret_file_wins(self):
        """The ``_FILE`` variant of a variable is read from the file, its trailing newline removed."""
        self.store(**{name: row[2] for name, row in MATRIX.items()})
        for name, row in MATRIX.items():
            spec = effective.FIELDS_BY_NAME[name]
            with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as secret_file:
                secret_file.write(row[0] + "\n")
            self.addCleanup(os.unlink, secret_file.name)
            with mock.patch.dict(os.environ, {f"{spec.env_var}_FILE": secret_file.name}):
                self.assertEqual(effective.resolve(spec), (row[1], "environment"), name)
                self.assertTrue(effective.is_locked(name))

    def test_empty_variable_is_not_set(self):
        """An empty environment variable does not lock the field."""
        self.store(mqtt_hosts="ui-broker")
        with mock.patch.dict(os.environ, {"MQTT_HOST": "", "MQTT_HOST_FILE": ""}):
            self.assertEqual(effective.resolve(effective.FIELDS_BY_NAME["mqtt_hosts"]), ("ui-broker", "ui"))
            self.assertFalse(effective.is_locked("mqtt_hosts"))

    def test_empty_secret_file(self):
        """An empty secret file locks the field with an empty value."""
        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as secret_file:
            pass
        self.addCleanup(os.unlink, secret_file.name)
        with mock.patch.dict(os.environ, {"MQTT_CLIENT_PASSWORD_FILE": secret_file.name}):
            self.assertEqual(effective.resolve(effective.FIELDS_BY_NAME["mqtt_password"]), (None, "environment"))

    def test_group_settings(self):
        """The settings dicts have the shape of KRAKEN_CONFIG_DATABASE and KRAKEN_MQTT."""
        self.store(config_db_name="ui_db", data_db_host="pg", mqtt_topics="x/#", realtime_history_size=5)
        environ = {"CONFIG_DATABASE_USER": "env-user", "MQTT_HOST": "env-broker", "DATABASE_USER": "kraken"}
        with mock.patch.dict(os.environ, environ):
            self.assertEqual(
                effective.config_database_settings(),
                DEFAULT_CONFIG_DATABASE | {"database": "ui_db", "username": "env-user"},
            )
            self.assertEqual(
                effective.data_database_settings(), DEFAULT_DATA_DATABASE | {"host": "pg", "username": "kraken"}
            )
            self.assertEqual(
                effective.mqtt_settings(),
                DEFAULT_MQTT | {"hosts": "env-broker", "topics": ["x/#"], "history_size": 5},
            )
        self.assertEqual(effective.value("realtime_history_size"), 5)

    def test_smtp_url(self):
        """The URL of the SMTP server gives the host, the encryption and the port, by default that of the encryption."""
        self.assertEqual(effective.email_settings(), {"host": None, "port": None, "security": None} | DEFAULT_EMAIL)
        cases = {
            "smtp://mail.example.com": ("mail.example.com", 25, "NONE"),
            "smtp+tls://mail.example.com": ("mail.example.com", 587, "STARTTLS"),
            "smtp+ssl://mail.example.com": ("mail.example.com", 465, "SSL"),
            "smtp+tls://mail.example.com:2525": ("mail.example.com", 2525, "STARTTLS"),
            "smtp+ssl://[2001:db8::25]": ("2001:db8::25", 465, "SSL"),
            "smtp://192.0.2.25:2525": ("192.0.2.25", 2525, "NONE"),
        }
        for url, expected in cases.items():
            config = effective.email_settings({"email_host": url})
            self.assertEqual((config["host"], config["port"], config["security"]), expected, url)
        self.store(email_host="smtp+ssl://mail.example.com", email_username="mailer")
        self.assertEqual(
            effective.email_settings(),
            DEFAULT_EMAIL | {"host": "mail.example.com", "port": 465, "security": "SSL", "username": "mailer"},
        )
        self.assertEqual(
            list(effective.email_settings()), ["host", "port", "security", "username", "password", "sender", "timeout"]
        )
        self.assertEqual(effective.overridden_fields(), {})
        with mock.patch.dict(os.environ, {"SMTP_HOST": "mail.example.com"}):  # Stops the server at startup
            self.assertEqual(effective.email_settings()["host"], None)

    def test_environment_errors(self):
        """The hosts in the environment are checked; the messages contain no password."""
        valid = {
            "SMTP_HOST": "smtp+ssl://smtp.example.com:465",
            "MQTT_HOST": "broker1, [::1]:1884",
            "DATABASE_HOST": "postgres://kraken:s3cret@pg:5432/sensors",
            "CONFIG_DATABASE_HOST": "mongodb://kraken:s3cret@db1,db2/?replicaSet=rs0",
            "DATABASE_TIMEOUT": "0.1",
            "CONFIG_DATABASE_TIMEOUT": "60",
            "REALTIME_HISTORY_SIZE": "100000",
            "DJANGO_SESSION_DAYS": "1",
        }
        with mock.patch.dict(os.environ, valid):
            self.assertEqual(effective.environment_errors(), {})
        invalid = {
            "SMTP_HOST": "bad_domain",
            "MQTT_HOST": "broker1,",
            "DATABASE_HOST": "postgres://kraken:s3cret@pg:0/sensors",
            "CONFIG_DATABASE_HOST": "http://kraken:s3cret@db1",
        }
        with mock.patch.dict(os.environ, invalid):
            errors = effective.environment_errors()
        self.assertEqual(list(errors), ["CONFIG_DATABASE_HOST", "DATABASE_HOST", "MQTT_HOST", "SMTP_HOST"])
        self.assertIn("Use smtp:// (no encryption), smtp+tls:// (STARTTLS) or smtp+ssl:// (SSL)", errors["SMTP_HOST"])
        self.assertIn("not a valid hostname", errors["MQTT_HOST"])
        self.assertIn("port between 1 and 65535", errors["DATABASE_HOST"])
        self.assertIn("mongodb://", errors["CONFIG_DATABASE_HOST"])
        self.assertNotIn("s3cret", " ".join(errors.values()))
        with mock.patch.dict(os.environ, {"CONFIG_DATABASE_HOST": "mongodb://kraken:s3cret@db1:99999"}):
            errors = effective.environment_errors()
        self.assertEqual(
            errors,
            {
                "CONFIG_DATABASE_HOST": (
                    "Not a valid MongoDB connection string: Port must be an integer between 0 and 65535."
                )
            },
        )
        for name in ("email_host", "data_db_host"):  # An empty variable is not set: nothing to check
            effective.FIELDS_BY_NAME[name].check_env(None)

    def test_environment_errors_numbers(self):
        """The numbers in the environment are checked with the bounds of the settings page."""
        invalid = {
            "CONFIG_DATABASE_TIMEOUT": "nan",
            "DATABASE_TIMEOUT": "0",  # No limit to libpq and PostgreSQL
            "SMTP_TIMEOUT": "61",
            "REALTIME_HISTORY_SIZE": "0",
            "DJANGO_SESSION_DAYS": "366",
        }
        with mock.patch.dict(os.environ, invalid):
            errors = effective.environment_errors()
        self.assertEqual(
            errors,
            {
                "CONFIG_DATABASE_TIMEOUT": "Must be between 0.1 and 60.",
                "DATABASE_TIMEOUT": "Must be between 0.1 and 60.",
                "REALTIME_HISTORY_SIZE": "Must be between 1 and 100000.",
                "SMTP_TIMEOUT": "Must be between 0.1 and 60.",
                "DJANGO_SESSION_DAYS": "Must be between 1 and 365.",
            },
        )

    def test_environment_topics_without_empty_entries(self):
        """Empty topics in the environment are dropped, like on the settings page."""
        for raw in ("a/#,", "a/#,,b", " a/# , , b ", ",a/#,b,"):
            with mock.patch.dict(os.environ, {"MQTT_SUBSCRIBE_TOPICS": raw}):
                expected = ["a/#", "b"] if "b" in raw else ["a/#"]
                self.assertEqual(effective.mqtt_settings()["topics"], expected, raw)

    def test_host_credentials_are_encoded(self):
        """Special characters of the credentials in the host are percent-encoded, from the environment and stored."""
        with mock.patch.dict(os.environ, {"CONFIG_DATABASE_HOST": "mongodb://kraken:p@ss/w+rd@env/x\n"}):
            self.assertEqual(effective.config_database_settings()["host"], "mongodb://kraken:p%40ss%2Fw%2Brd@env/x")
        self.store(config_db_host="mongodb://kraken:p@ss@ui")
        self.assertEqual(effective.config_database_settings()["host"], "mongodb://kraken:p%40ss@ui")

    def test_overrides(self):
        """Unsaved values replace stored ones, None clears them; the environment still wins."""
        self.store(config_db_name="ui_db", config_db_username="ui-user")
        with mock.patch.dict(os.environ, {"CONFIG_DATABASE_HOST": "mongodb://env:27017"}):
            config = effective.config_database_settings(
                {"config_db_name": "other", "config_db_username": None, "config_db_host": "mongodb://x"}
            )
        self.assertEqual(config["database"], "other")
        self.assertIsNone(config["username"])
        self.assertEqual(config["host"], "mongodb://env:27017")
        self.assertEqual(effective.mqtt_settings({"mqtt_topics": "a,b"})["topics"], ["a", "b"])

    @override_settings(KRAKEN_CONFIG_DATABASE={}, KRAKEN_DATA_DATABASE={}, KRAKEN_MQTT={}, KRAKEN_WEB={})
    def test_builtin_defaults(self):
        """Keys missing in the settings dicts fall back to the built-in defaults."""
        self.assertEqual(
            effective.config_database_settings(),
            {
                "host": "mongodb://localhost:27017",
                "username": None,
                "password": None,
                "database": "sensor_config",
                "timeout": 2.0,
            },
        )
        self.assertEqual(
            effective.data_database_settings(),
            {"host": None, "username": None, "password": None, "database": "sensors", "timeout": 5.0},
        )
        self.assertEqual(
            effective.mqtt_settings(),
            {"hosts": "localhost", "username": None, "password": None, "topics": ["#"], "history_size": 1000},
        )
        self.assertEqual((effective.value("session_days"), effective.value("log_level")), (14, "INFO"))

    def test_describe(self):
        """Every field is described; secrets never carry a value."""
        self.store(mqtt_password="ui-pw", mqtt_topics="a/#,b")
        with mock.patch.dict(os.environ, {"CONFIG_DATABASE_PASSWORD": "env-pw"}):
            fields = {field["name"]: field for field in effective.describe()}
        self.assertEqual(list(fields), list(MATRIX))
        self.assertEqual(
            fields["mqtt_password"],
            {
                "name": "mqtt_password",
                "group": "mqtt",
                "group_label": "MQTT broker",
                "label": "Password",
                "help": None,
                "placeholder": None,
                "type": "string",
                "min": None,
                "max": None,
                "step": None,
                "choices": None,
                "value": None,
                "default": None,
                "is_secret": True,
                "is_set": True,
                "source": "ui",
                "locked": False,
                "overridden_by": None,
                "env_var": "MQTT_CLIENT_PASSWORD",
                "sent_to": ["mqtt_hosts"],
            },
        )
        self.assertEqual(
            {key: fields["config_db_password"][key] for key in ("value", "is_set", "source", "locked")},
            {"value": None, "is_set": True, "source": "environment", "locked": True},
        )
        self.assertEqual(fields["mqtt_topics"]["value"], "a/#,b")
        self.assertEqual(fields["mqtt_topics"]["default"], "#")
        self.assertEqual(fields["mqtt_username"]["value"], None)
        self.assertFalse(fields["mqtt_username"]["is_set"])
        self.assertEqual(fields["config_db_timeout"]["value"], 2.0)
        self.assertEqual(
            {key: fields["config_db_timeout"][key] for key in ("type", "min", "max", "step", "choices")},
            {"type": "number", "min": 0.1, "max": 60.0, "step": None, "choices": None},
        )
        self.assertEqual(
            {key: fields["realtime_history_size"][key] for key in ("type", "min", "max", "step")},
            {"type": "integer", "min": 1, "max": 100000, "step": 1},
        )
        self.assertEqual(
            {
                key: fields["session_days"][key]
                for key in ("group", "group_label", "type", "min", "max", "step", "value")
            },
            {
                "group": "web",
                "group_label": "Web interface",
                "type": "integer",
                "min": 1,
                "max": 365,
                "step": 1,
                "value": 14,
            },
        )
        self.assertIn("existing sessions keep their expiry", fields["session_days"]["help"])
        self.assertEqual(fields["email_host"]["placeholder"], "smtp+ssl://example.com")
        self.assertIn("smtp+ssl://user:password@host:port", fields["email_host"]["help"])
        self.assertEqual(
            {key: fields["log_level"][key] for key in ("type", "min", "max", "step", "choices", "value", "default")},
            {
                "type": "choice",
                "min": None,
                "max": None,
                "step": None,
                "choices": ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
                "value": "INFO",
                "default": "INFO",
            },
        )
        self.assertEqual({field["group"] for field in fields.values()}, set(effective.GROUPS))
        self.assertNotIn("ui-pw", str(fields))
        self.assertNotIn("env-pw", str(fields))


class CacheTests(TestCase):
    """The values of the settings page are cached and the cache follows the saved row."""

    def setUp(self):
        isolate_settings(self)

    def test_cached(self):
        """The row is read once; saving and deleting update the cache without another query."""
        with self.assertNumQueries(1):
            self.assertEqual(effective.ui_values(), {})
            self.assertEqual(effective.ui_values(), {})
        instance = ServiceSettings.load()
        instance.mqtt_hosts = "broker"
        instance.save()
        with self.assertNumQueries(0):
            self.assertEqual(effective.ui_values(), {"mqtt_hosts": "broker"})
        instance.delete()
        with self.assertNumQueries(1):
            self.assertEqual(effective.ui_values(), {})

    def test_last_change(self):
        """When the settings were last changed is cached with the values; the user by its id, see below."""
        self.assertEqual(effective.last_change(), {"updated_at": None, "updated_by": None})
        user = get_user_model().objects.create_user("bob")
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
        instance.updated_by = user
        instance.save()
        effective.invalidate()
        self.assertEqual(effective.last_change(), {"updated_at": "2026-12-07T09:30:00+00:00", "updated_by": "bob"})
        instance.mqtt_hosts = "broker"
        instance.save()
        # Only the name is read: the row is not
        with self.assertNumQueries(1):
            self.assertEqual(effective.last_change()["updated_by"], "bob")
        with mock.patch.object(effective, "_load", return_value=None):
            effective.invalidate()
            self.assertEqual(effective.last_change(), {"updated_at": None, "updated_by": None})

    def test_last_change_follows_renames(self):
        """A user renamed or deleted after the settings were cached is shown with the new name, or not at all."""
        user = get_user_model().objects.create_user("bob")
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
        instance.updated_by = user
        instance.save()
        self.assertEqual(effective.last_change()["updated_by"], "bob")
        user.username = "robert"
        user.save()
        self.assertEqual(effective.last_change()["updated_by"], "robert")
        user.delete()
        self.assertEqual(effective.last_change(), {"updated_at": "2026-12-07T09:30:00+00:00", "updated_by": None})

    def test_last_change_without_user_table(self):
        """If the name cannot be read, the change is shown without it."""
        user = get_user_model().objects.create_user("bob")
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
        instance.updated_by = user
        instance.save()
        with mock.patch.object(effective, "_username_of", side_effect=OperationalError("no such table")):
            with self.assertLogs("service.effective", level="DEBUG") as logs:
                self.assertIsNone(effective.last_change()["updated_by"])
        self.assertIn("no such table", logs.output[0])

    def test_read_from_database(self):
        """An empty cache is filled from the stored row."""
        ServiceSettings.objects.create(mqtt_topics="a/#", realtime_history_size=7)
        effective.invalidate()
        self.assertEqual(effective.ui_values(), {"mqtt_topics": "a/#", "realtime_history_size": 7})

    def test_missing_table(self):
        """If the table does not exist (before migrate), the environment and defaults are used and nothing cached."""
        with mock.patch.object(
            ServiceSettings.objects, "filter", side_effect=OperationalError("no such table: service_servicesettings")
        ):
            with self.assertLogs("service.effective", level="DEBUG") as logs:
                self.assertEqual(effective.ui_values(), {})
            self.assertIn("no such table", logs.output[0])
            with override_settings(KRAKEN_MQTT=DEFAULT_MQTT):
                self.assertEqual(effective.value("mqtt_hosts"), "default-broker")
        self.assertIsNone(effective._cache)  # pylint: disable=protected-access

    def test_concurrent_save(self):
        """Values saved while the cache is being filled are not overwritten with older ones."""
        instance = ServiceSettings(mqtt_hosts="newer")

        def load():
            effective.store(instance)
            return {"mqtt_hosts": "older"}, effective.change_of(None)

        with mock.patch.object(effective, "_load", side_effect=load):
            self.assertEqual(effective.ui_values(), {"mqtt_hosts": "newer"})

    def test_model(self):
        """There is only one row."""
        first = ServiceSettings.load()
        self.assertEqual(first.pk, 1)
        second = ServiceSettings(mqtt_hosts="x")
        second.save()
        self.assertEqual(second.pk, 1)
        self.assertEqual(ServiceSettings.objects.count(), 1)
        self.assertEqual(ServiceSettings.load().mqtt_hosts, "x")
        self.assertEqual(str(first), "Service settings")


class EventLoopTests(SimpleTestCase):
    """On the event loop, the row is read in a helper thread."""

    databases = {"default"}

    def setUp(self):
        isolate_settings(self)

    async def test_read_in_thread(self):
        """The ORM is not used on the event loop thread."""
        threads = []

        def query():
            threads.append(threading.current_thread())
            return {"mqtt_hosts": "broker"}, effective.change_of(None)

        with mock.patch.object(effective, "_query", side_effect=query):
            self.assertEqual(effective.ui_values(), {"mqtt_hosts": "broker"})
        self.assertIsNot(threads[0], threading.current_thread())

    async def test_query_in_thread(self):
        """A real query works from the event loop, too."""
        self.assertEqual(effective.ui_values(), {})

    async def test_name_read_in_thread(self):
        """The name of the user who last changed the settings is read in a helper thread on the event loop."""
        threads = []

        def username_of(user_id):
            threads.append(threading.current_thread())
            return f"user {user_id}"

        stored: tuple[dict, dict] = ({}, {"updated_at": None, "updated_by": 7})
        with (
            mock.patch.object(effective, "_stored", return_value=stored),
            mock.patch.object(effective, "_username_of", side_effect=username_of),
        ):
            self.assertEqual(effective.last_change(), {"updated_at": None, "updated_by": "user 7"})
        self.assertIsNot(threads[0], threading.current_thread())


class ValidationTests(TestCase):
    """The values sent by the settings page. Some depend on the stored host of the configuration database."""

    def setUp(self):
        isolate_settings(self)

    def assert_invalid(self, name, value, message):
        """The value of the field is rejected with the message."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({name: value})
        self.assertEqual(list(context.exception.errors), [name])
        self.assertIn(message, context.exception.errors[name][0])

    def test_valid(self):
        """Valid values are normalized."""
        self.assertEqual(
            clean_values(
                {
                    "config_db_host": " mongodb+srv://db.example.com ",
                    "config_db_username": "",
                    "config_db_password": " pw ",
                    "config_db_name": "sensors",
                    "config_db_timeout": 3,
                    "mqtt_hosts": "a:1883, [::1]:1884",
                    "email_host": " SMTP+SSL://[2001:DB8::25]/ ",
                    "mqtt_username": "user",
                    "mqtt_password": "",
                    "mqtt_topics": " a/# ,, b/+ ",
                    "realtime_history_size": 100000,
                    "session_days": 365,
                    "log_level": " warning ",
                }
            ),
            {
                "config_db_host": "mongodb+srv://db.example.com",
                "config_db_username": None,
                "config_db_password": " pw ",
                "config_db_name": "sensors",
                "config_db_timeout": 3.0,
                "mqtt_hosts": "a:1883,[::1]:1884",
                "email_host": "smtp+ssl://[2001:db8::25]",
                "mqtt_username": "user",
                "mqtt_password": None,
                "mqtt_topics": "a/#,b/+",
                "realtime_history_size": 100000,
                "session_days": 365,
                "log_level": "WARNING",
            },
        )
        self.assertEqual(
            clean_values({"config_db_timeout": 0.1, "session_days": 1, "log_level": ""}),
            {"config_db_timeout": 0.1, "session_days": 1, "log_level": None},
        )
        self.assertEqual(clean_values({"data_db_timeout": 2.5}), {"data_db_timeout": 2.5})
        self.assertEqual(clean_values({"data_db_timeout": None}), {"data_db_timeout": None})
        self.assertEqual(
            clean_values({"mqtt_topics": ["a", "b/#"], "mqtt_hosts": None}),
            {
                "mqtt_topics": "a,b/#",
                "mqtt_hosts": None,
            },
        )
        self.assertEqual(
            clean_values({"config_db_host": "", "config_db_name": "  "}),
            {
                "config_db_host": None,
                "config_db_name": None,
            },
        )
        self.assertEqual(
            clean_values({"mqtt_topics": "", "mqtt_hosts": " "}), {"mqtt_topics": None, "mqtt_hosts": None}
        )

    def test_invalid(self):
        """Invalid values are rejected per field."""
        self.assert_invalid("unknown", 1, "Unknown setting")
        self.assert_invalid("config_db_username", 1, "Must be a string")
        self.assert_invalid("config_db_username", "x" * 256, "At most 255")
        self.assert_invalid("config_db_password", 1, "Must be a string")
        self.assert_invalid("config_db_password", "x" * 256, "At most 255")
        self.assert_invalid("config_db_host", "http://db", "mongodb://")
        for host, message in {
            "mongodb://db:99999": "Port must be an integer",
            "mongodb://db/?replicaSet": "MongoDB URI options are key=value pairs",
            "mongodb+srv://cluster.example.com/?replicaSet": "MongoDB URI options are key=value pairs",
        }.items():
            self.assert_invalid("config_db_host", host, f"Not a valid MongoDB connection string: {message}")
        self.assert_invalid("config_db_name", "a.b", "must not contain")
        self.assert_invalid("config_db_name", "x" * 64, "At most 63")
        for value in (True, "1", float("nan")):
            self.assert_invalid("config_db_timeout", value, "Must be a number")
        self.assert_invalid("config_db_timeout", 10**400, "Must be between 0.1 and 60")  # Too large for a float
        for value in (0, 0.05, -1, 61):
            self.assert_invalid("config_db_timeout", value, "between 0.1 and 60")
        for value in (0.05, 61):
            self.assert_invalid("data_db_timeout", value, "between 0.1 and 60")
        for value in ("bad host", "pg:0", "pg:65536", "pg:", "postgres://pg:0", "postgres://[pg"):
            self.assert_invalid("data_db_host", value, "Must be a hostname or hostname:port")
        self.assert_invalid("data_db_host", "mysql://pg/x", "Unsupported scheme")
        self.assert_invalid("data_db_host", "postgres://pg/x?nope=1", "Unknown connection parameter")
        self.assert_invalid("data_db_host", "postgres://" + "x" * 2048, "At most 2048")
        self.assert_invalid("data_db_name", "x" * 64, "At most 63")
        self.assert_invalid("mqtt_hosts", "bad host", "not a valid hostname")
        invalid_urls = {
            "smtp://smtp.example.com:65536": "invalid port number",
            "smtp+tls://bad host": "not a valid",
            "smtp://bad_domain": "not a valid",
            "smtp://[smtp]:25": "not a valid",
            "smtp+ssl://example.com:x": "not a valid",
            "smtp.example.com": "Must be a URL with the encryption as scheme. Use smtp://",
            "smtp.example.com:465": "Must be a URL with the encryption as scheme. Use smtp://",
            "//smtp.example.com": "Must be a URL with the encryption as scheme. Use smtp://",
            "2001:db8::25": "Must be a URL with the encryption as scheme. Use smtp://",
            "smtp+starttls://smtp.example.com": "Unknown scheme smtp+starttls://. Use",
            "smtps://smtp.example.com": "smtps:// is ambiguous",
            "smtp+ssl://smtp.example.com/x": "path, a query or a fragment",
            "smtp://smtp.example.com?a=1": "path, a query or a fragment",
            "smtp://smtp.example.com#x": "path, a query or a fragment",
            "smtp+ssl://": "Must name the server after smtp+ssl://",
            "smtp+ssl:///": "Must name the server after smtp+ssl://",
            "smtp+ssl://2001:db8::25": "enclosed in brackets",
            "smtp://" + "x" * 250: "At most 255",
        }
        for value, message in invalid_urls.items():
            self.assert_invalid("email_host", value, message)
        cleaned = {
            "smtp+tls://mail.example.com:2525": "smtp+tls://mail.example.com:2525",
            "smtp+ssl://mail.example.com:465": "smtp+ssl://mail.example.com:465",
            "Smtp://192.0.2.25": "smtp://192.0.2.25",
            "smtp+ssl://[2001:DB8::25]:587": "smtp+ssl://[2001:db8::25]:587",
            "smtp+ssl://mail.example.com:0": "smtp+ssl://mail.example.com",
        }
        for url, expected in cleaned.items():
            self.assertEqual(clean_values({"email_host": url}), {"email_host": expected}, url)
        self.assert_invalid("mqtt_topics", "a/#/b", "not a valid topic filter")
        self.assert_invalid("mqtt_topics", " , ", "At least one topic")
        self.assert_invalid("mqtt_topics", ["a", 1], "list of strings")
        self.assert_invalid("mqtt_topics", 1, "Must be a string")
        for value in (True, 1.5, "5"):
            self.assert_invalid("realtime_history_size", value, "Must be an integer")
        for value in (0, 100001):
            self.assert_invalid("realtime_history_size", value, "between 1 and 100000")
        for value in (True, 1.5, "5"):
            self.assert_invalid("session_days", value, "Must be an integer")
        for value in (0, 366):
            self.assert_invalid("session_days", value, "between 1 and 365")
        self.assert_invalid("log_level", "verbose", "Must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL")
        self.assert_invalid("log_level", 10, "Must be a string")

    def test_data_database(self):
        """A PostgreSQL host is a hostname, a Docker service name or an IPv4 address, with an optional port."""
        values = {"data_db_host": " db_timescale:5433 ", "data_db_username": "kraken", "data_db_name": "sensors"}
        self.assertEqual(clean_values(values), values | {"data_db_host": "db_timescale:5433"})
        self.assertEqual(clean_values({"data_db_host": "192.0.2.1"}), {"data_db_host": "192.0.2.1"})
        self.assertEqual(clean_values({"data_db_host": ""}), {"data_db_host": None})
        # A URL, with the credentials percent-encoded
        self.assertEqual(
            clean_values({"data_db_host": " postgres://kraken:p@ss/w@pg:5433/data?sslmode=require "}),
            {"data_db_host": "postgres://kraken:p%40ss%2Fw@pg:5433/data?sslmode=require"},
        )
        self.assertEqual(
            clean_values({"data_db_host": "postgres:////var/run/postgresql/x"}),
            {"data_db_host": "postgres:////var/run/postgresql/x"},
        )

    def test_several_errors(self):
        """All errors are reported at once."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"config_db_timeout": 0, "realtime_history_size": 0, "mqtt_hosts": "ok"})
        self.assertEqual(set(context.exception.errors), {"config_db_timeout", "realtime_history_size"})

    def test_locked(self):
        """Fields set in the environment are rejected, whatever the value, before the values are checked."""
        with (
            tempfile.NamedTemporaryFile("w", encoding="utf-8") as secret,  # A secret file that can be read
            mock.patch.dict(os.environ, {"MQTT_HOST": "env", "MQTT_CLIENT_PASSWORD_FILE": secret.name}),
            self.assertRaises(LockedFieldsError) as context,
        ):
            clean_values({"mqtt_hosts": None, "mqtt_password": "pw", "mqtt_username": 1, "unknown": 1})
        self.assertEqual(context.exception.fields, ["mqtt_hosts", "mqtt_password"])
        self.assertIn("mqtt_hosts, mqtt_password", str(context.exception))


class RoleTests(SimpleTestCase):
    """The roles mapped onto the user flags."""

    def test_roles(self):
        """Setting a role sets the flags; an admin is staff, too."""
        user = get_user_model()(username="alice")
        self.assertEqual(role_of(user), "viewer")
        for role, flags in (("admin", (True, True)), ("editor", (True, False)), ("viewer", (False, False))):
            set_role(user, role)
            self.assertEqual((user.is_staff, user.is_superuser), flags)
            self.assertEqual(role_of(user), role)
        with self.assertRaises(ValueError):
            set_role(user, "owner")
        self.assertEqual(role_of(AnonymousUser()), "viewer")

    def test_context_processor(self):
        """Templates get the role of the logged-in user."""
        request = RequestFactory().get("/")
        self.assertEqual(user_role(request), {"user_role": None})
        request.user = AnonymousUser()
        self.assertEqual(user_role(request), {"user_role": None})
        request.user = get_user_model()(username="alice", is_staff=True)
        self.assertEqual(user_role(request), {"user_role": "editor"})


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE, KRAKEN_MQTT=DEFAULT_MQTT, KRAKEN_WEB=DEFAULT_WEB)
class HostCredentialsTests(TestCase):
    """Credentials in the host of the configuration database replace the username and password."""

    HOST = "mongodb://kraken:s%40cret@db:27017/sensors"

    def setUp(self):
        isolate_settings(self)

    def store(self, **values):
        """Store values on the settings page."""
        instance = ServiceSettings.load()
        for name, value in values.items():
            setattr(instance, name, value)
        instance.save()

    def describe(self):
        """The described fields by name."""
        return {field["name"]: field for field in effective.describe()}

    def test_client_options(self):
        """The separate credentials are only passed without credentials in the host."""
        config = {"host": "mongodb://db", "username": "user", "password": "pw"}
        self.assertEqual(effective.config_database_credentials(config), {"username": "user", "password": "pw"})
        self.assertEqual(effective.config_database_credentials(config | {"password": None}), {"username": "user"})
        for host in (self.HOST, "mongodb://user@db"):
            self.assertEqual(effective.config_database_credentials(config | {"host": host}), {})

    def test_describe_environment(self):
        """A host in the environment is shown masked; username and password are overridden by it."""
        self.store(config_db_username="ui-user")
        environ = {"CONFIG_DATABASE_HOST": self.HOST, "CONFIG_DATABASE_PASSWORD": "env-pw"}
        with mock.patch.dict(os.environ, environ):
            fields = self.describe()
        host = fields["config_db_host"]
        self.assertEqual((host["value"], host["source"], host["locked"]), (MASKED, "environment", True))
        self.assertIsNone(host["overridden_by"])
        spec = effective.FIELDS_BY_NAME["config_db_host"]
        assert isinstance(spec, effective.HostField)
        for name in spec.replaces.values():
            self.assertEqual(fields[name]["overridden_by"], "config_db_host")
        self.assertEqual(
            (fields["config_db_username"]["value"], fields["config_db_username"]["locked"]), ("ui-user", False)
        )
        self.assertTrue(fields["config_db_password"]["locked"])
        self.assertNotIn("s%40cret", str(fields))
        self.assertNotIn("s@cret", str(fields))
        self.assertNotIn("env-pw", str(fields))

    def test_describe_settings_page(self):
        """A host stored on the page and the default host are masked, too."""
        self.store(config_db_host=self.HOST)
        fields = self.describe()
        self.assertEqual((fields["config_db_host"]["value"], fields["config_db_host"]["source"]), (MASKED, "ui"))
        self.assertEqual(fields["config_db_password"]["overridden_by"], "config_db_host")
        with override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"host": self.HOST}):
            self.store(config_db_host=None)
            fields = self.describe()
        self.assertEqual((fields["config_db_host"]["value"], fields["config_db_host"]["default"]), (MASKED, MASKED))
        self.store(config_db_host="mongodb://db")
        self.assertIsNone(self.describe()["config_db_username"]["overridden_by"])

    def test_warning(self):
        """A warning without the password names the ignored settings."""
        with self.assertNoLogs("service.effective", "WARNING"):
            effective.warn_ignored_credentials()  # No credentials in the host
        self.store(config_db_host=self.HOST)
        with self.assertNoLogs("service.effective", "WARNING"):
            effective.warn_ignored_credentials()  # Nothing ignored
        self.store(config_db_username="ui-user")
        with self.assertLogs("service.effective", "WARNING") as logs:
            effective.warn_ignored_credentials()
        self.assertEqual(
            logs.output,
            [
                "WARNING:service.effective:The host of the configuration database "
                f"({MASKED}) contains the credentials. They are used, the username stored on the settings page is "
                "ignored."
            ],
        )
        with mock.patch.dict(os.environ, {"CONFIG_DATABASE_PASSWORD": "env-pw"}):
            with self.assertLogs("service.effective", "WARNING") as logs:
                effective.warn_ignored_credentials()
        self.assertIn(
            "the username stored on the settings page and CONFIG_DATABASE_PASSWORD are ignored.", logs.output[0]
        )
        self.assertNotIn("cret", logs.output[0])
        self.assertNotIn("env-pw", logs.output[0])


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE)
class HostValidationTests(TestCase):
    """Saving a host with credentials on the settings page."""

    HOST = "mongodb://kraken:s%40cret@db:27017/sensors"

    def setUp(self):
        isolate_settings(self)
        ServiceSettings.objects.create(config_db_host=self.HOST)

    def assert_invalid(self, data, errors):
        """The values are rejected with errors that contain the messages."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values(data)
        self.assertEqual(list(context.exception.errors), list(errors))
        for name, message in errors.items():
            self.assertIn(message, context.exception.errors[name][0])

    def test_masked_password_is_kept(self):
        """The unchanged masked host gets the stored password back."""
        self.assertEqual(clean_values({"config_db_host": MASKED}), {"config_db_host": self.HOST})
        self.assertEqual(clean_values({"config_db_host": f" {MASKED} "}), {"config_db_host": self.HOST})

    def test_new_password(self):
        """A new password replaces the stored one."""
        self.assertEqual(
            clean_values({"config_db_host": "mongodb://kraken:new%2Fpw@db"}),
            {"config_db_host": "mongodb://kraken:new%2Fpw@db"},
        )

    def test_masked_password_with_other_changes(self):
        """
        The masked password is not kept if anything else in the host changed (e.g. another server, which would receive
        the stored password) or without a stored password.
        """
        self.assert_invalid({"config_db_host": "mongodb://admin:********@db"}, {"config_db_host": "nothing else"})
        self.assert_invalid(
            {"config_db_host": "mongodb://kraken:********@attacker.example.com/x"}, {"config_db_host": "nothing else"}
        )
        ServiceSettings.objects.update(config_db_host="mongodb://kraken@db")
        effective.invalidate()
        self.assert_invalid({"config_db_host": MASKED}, {"config_db_host": "nothing else"})

    def test_unescaped(self):
        """Special characters in the credentials are encoded automatically."""
        self.assertEqual(
            clean_values({"config_db_host": "mongodb://kraken:p@ss/w+rd@db"}),
            {"config_db_host": "mongodb://kraken:p%40ss%2Fw%2Brd@db"},
        )

    def test_credentials_are_taken_from_the_host(self):
        """Username and password cannot be set while the (new) host contains credentials, but can be cleared."""
        self.assert_invalid(
            {"config_db_username": "user", "config_db_password": "pw"},
            {"config_db_username": "Taken from the host URL", "config_db_password": "Taken from the host URL"},
        )
        self.assertEqual(
            clean_values({"config_db_username": None, "config_db_password": ""}),
            {"config_db_username": None, "config_db_password": None},
        )
        self.assertEqual(
            clean_values({"config_db_host": "mongodb://db", "config_db_username": "user"}),
            {"config_db_host": "mongodb://db", "config_db_username": "user"},
        )
        self.assert_invalid(
            {"config_db_host": "mongodb://db", "config_db_username": "user", "config_db_name": "a.b"},
            {"config_db_name": "must not contain"},
        )
        self.assert_invalid(
            {"config_db_host": "mongodb://u@db", "config_db_password": "pw"},
            {"config_db_password": "Taken from the host URL"},
        )
        # An invalid host is reported on its own.
        self.assert_invalid(
            {"config_db_host": "http://u@db", "config_db_password": "pw"}, {"config_db_host": "mongodb://"}
        )


DATA_HOST = "postgres://kraken:s%40cret@pg:5433/data"
DATA_MASKED = "postgres://kraken:********@pg:5433/data"


@override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE, KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE)
class DataHostUrlTests(TestCase):
    """The parts of a URL in the host of the sensor data database replace the separate settings."""

    def setUp(self):
        isolate_settings(self)

    def store(self, **values):
        """Store values on the settings page."""
        instance = ServiceSettings.load()
        for name, value in values.items():
            setattr(instance, name, value)
        instance.save()

    def describe(self):
        """The described fields by name."""
        return {field["name"]: field for field in effective.describe()}

    def test_environment(self):
        """A URL in the environment is percent-encoded and shown masked; its parts override the separate fields."""
        environ = {"DATABASE_HOST": "postgres://kraken:s@cret@pg:5433/data\n", "DATABASE_PASSWORD": "env-pw"}
        with mock.patch.dict(os.environ, environ):
            self.assertEqual(effective.data_database_settings()["host"], DATA_HOST)
            fields = self.describe()
        self.assertEqual((fields["data_db_host"]["value"], fields["data_db_host"]["locked"]), (DATA_MASKED, True))
        spec = effective.FIELDS_BY_NAME["data_db_host"]
        assert isinstance(spec, effective.HostField)
        for name in spec.replaces.values():
            self.assertEqual(fields[name]["overridden_by"], "data_db_host")
        self.assertNotIn("s@cret", str(fields))
        self.assertNotIn("s%40cret", str(fields))
        self.assertNotIn("env-pw", str(fields))
        with mock.patch.dict(os.environ, {"DATABASE_HOST": "\n"}):  # An empty secret file
            self.assertIsNone(effective.data_database_settings()["host"])

    def test_partial_url(self):
        """Only the parts given in the URL override their fields."""
        self.store(data_db_host="postgres://kraken@pg")
        fields = self.describe()
        self.assertEqual(fields["data_db_username"]["overridden_by"], "data_db_host")
        self.assertIsNone(fields["data_db_password"]["overridden_by"])
        self.assertIsNone(fields["data_db_name"]["overridden_by"])
        self.store(data_db_host="pg:5433")
        self.assertIsNone(self.describe()["data_db_username"]["overridden_by"])

    def test_round_trip(self):
        """The masked URL sent back unchanged keeps the password; with any other change it is rejected."""
        self.store(data_db_host=DATA_HOST)
        self.assertEqual(clean_values({"data_db_host": DATA_MASKED}), {"data_db_host": DATA_HOST})
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"data_db_host": "postgres://kraken:********@other:5433/data"})
        self.assertIn("Enter the password", context.exception.errors["data_db_host"][0])
        self.assertEqual(
            clean_values({"data_db_host": "postgres://kraken:new@other/data"}),
            {"data_db_host": "postgres://kraken:new@other/data"},
        )

    def test_parts_cannot_be_set(self):
        """A username, password or database name given in the (new) URL cannot be set separately."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values(
                {
                    "data_db_host": DATA_HOST,
                    "data_db_username": "user",
                    "data_db_password": "pw",
                    "data_db_name": "db",
                }
            )
        errors = context.exception.errors
        self.assertEqual(set(errors), {"data_db_username", "data_db_password", "data_db_name"})
        self.assertIn("Remove the user name from the host URL", errors["data_db_username"][0])
        self.assertIn("Remove the password from the host URL", errors["data_db_password"][0])
        self.assertIn("Remove the database name from the host URL", errors["data_db_name"][0])
        # The stored URL counts, too; parts it leaves out and clearing are allowed.
        self.store(data_db_host="postgres://kraken@pg")
        self.assertEqual(
            clean_values({"data_db_password": "pw", "data_db_name": "db", "data_db_username": None}),
            {"data_db_password": "pw", "data_db_name": "db", "data_db_username": None},
        )
        # An invalid host is reported alone.
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"data_db_host": "postgres://u@pg:0", "data_db_username": "user"})
        self.assertEqual(set(context.exception.errors), {"data_db_host"})

    def test_warning(self):
        """A warning without the password names the ignored settings."""
        with self.assertNoLogs("service.effective", "WARNING"):
            effective.warn_ignored_credentials()  # No host
        self.store(data_db_host=DATA_HOST)
        with self.assertNoLogs("service.effective", "WARNING"):
            effective.warn_ignored_credentials()  # Nothing ignored: the default database name does not count
        self.store(data_db_username="ui-user")
        with (
            tempfile.NamedTemporaryFile("w", encoding="utf-8") as secret,  # A secret file that can be read
            mock.patch.dict(os.environ, {"DATABASE_PASSWORD_FILE": secret.name, "DATABASE_NAME": "env_db"}),
            mock.patch.object(effective, "env", return_value="env-pw"),
            self.assertLogs("service.effective", "WARNING") as logs,
        ):
            effective.warn_ignored_credentials()
        self.assertEqual(
            logs.output,
            [
                f"WARNING:service.effective:The host of the sensor data database ({DATA_MASKED}) contains the user "
                "name, password and database name. They are used, the username stored on the settings page, "
                "DATABASE_PASSWORD and DATABASE_NAME are ignored."
            ],
        )
        self.assertNotIn("cret", logs.output[0])
        self.assertNotIn("env-pw", logs.output[0])
