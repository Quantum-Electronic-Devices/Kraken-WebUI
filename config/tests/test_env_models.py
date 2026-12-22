"""Tests of the settings of the web interface read from the environment (config.env_models)."""

import io
import os
import re
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from config.env_models import (
    BASE_DIR,
    SETTINGS,
    DataDatabaseSettings,
    DjangoSettings,
    MqttSettings,
    WebSettings,
    load_environment,
    secret,
    startup_settings,
    variable_source,
)
from config.settings_sources import SettingsError, env_name, is_set, load_settings, read_settings
from config.tests.helpers import MODELS, ignore_dotenv, keep_startup_settings

SAMPLE_DOTENV = BASE_DIR / ".env.example"
# Listed in .env.example, but read by uvicorn in the container environment (and by "manage.py serve").
UVICORN_VARIABLES = ("UVICORN_PORT", "UVICORN_HOST", "FORWARDED_ALLOW_IPS")
# Read from the environment, but not meant to be set by hand: set by "manage.py serve --reload"
INTERNAL_VARIABLES = ("KRAKEN_SERVE_RELOAD",)
# Shown in .env.example with the value the program ends up with, which is not the default of the field: the default
# depends on other settings, is resolved elsewhere, or is that of uvicorn.
COMPUTED_DEFAULTS = {
    "DJANGO_SECURE_COOKIES": "true unless DJANGO_DEBUG is on",
    "DJANGO_DATABASE_PATH": "data/webui.sqlite3 below the project directory",
    "FORWARDED_ALLOW_IPS": "the default of uvicorn",
}


class EnvModelsTests(SimpleTestCase):
    """The settings of the web interface read from the environment and the .env file next to manage.py."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        ignore_dotenv(self)
        keep_startup_settings(self)

    @skipUnless(SAMPLE_DOTENV.exists(), ".env.example is not part of the Docker image")
    def test_sample_dotenv(self):
        """.env.example sets nothing as shipped and lists the variables the web interface reads."""
        for model in MODELS:
            with mock.patch.dict(model.model_config, {"env_file": SAMPLE_DOTENV}):
                self.assertEqual(read_settings(model).model_fields_set, set(), model)
        with open(SAMPLE_DOTENV, encoding="utf-8") as file:
            names = re.findall(r"^#([A-Z][A-Z0-9_]+)=", file.read(), flags=re.MULTILINE)
        variables = {env_name(model, field) for model in MODELS for field in model.model_fields}
        self.assertEqual(set(names), variables - set(INTERNAL_VARIABLES))
        with open(BASE_DIR / "Dockerfile", encoding="utf-8") as file:
            dockerfile = file.read()
        for name in UVICORN_VARIABLES:
            self.assertIn(name, dockerfile)

    @skipUnless(SAMPLE_DOTENV.exists(), ".env.example is not part of the Docker image")
    def test_sample_dotenv_values(self):
        """The values .env.example shows are the defaults: read through the models, they give the default values."""
        with open(SAMPLE_DOTENV, encoding="utf-8") as file:
            shown = dict(re.findall(r"^#([A-Z][A-Z0-9_]+)=(.*)$", file.read(), flags=re.MULTILINE))
        fields = {env_name(model, field): (model, field) for model in MODELS for field in model.model_fields}
        for name, value in shown.items():
            if name in COMPUTED_DEFAULTS:
                continue
            model, field = fields[name]
            with self.subTest(name), mock.patch.dict(os.environ, {name: value}):
                default = str(model.model_fields[field].get_default(call_default_factory=True))
                self.assertEqual(str(getattr(read_settings(model), field)), default, f"{name}={value}")
        self.assertLessEqual(set(COMPUTED_DEFAULTS), set(shown))

    def test_dotenv(self):
        """A .env file fills in missing variables, set variables win, and its values count as set."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            dotenv = Path(tmp_dir) / ".env"
            dotenv.write_text("MQTT_HOST=broker.from-file\nLOG_LEVEL=debug\n", encoding="utf-8")
            os.environ["LOG_LEVEL"] = "ERROR"
            with (
                mock.patch.dict(MqttSettings.model_config, {"env_file": dotenv}),
                mock.patch.dict(WebSettings.model_config, {"env_file": dotenv}),
            ):
                mqtt, web = read_settings(MqttSettings), read_settings(WebSettings)
        self.assertEqual((mqtt.host, web.log_level), ("broker.from-file", "ERROR"))
        self.assertTrue(is_set(mqtt, "host"))
        self.assertFalse(is_set(mqtt, "client_user"))

    def test_line_break(self):
        """A line break at the end of a value is dropped; an optional value that is empty then is not set."""
        os.environ.update(
            {"MQTT_HOST": "broker\r\n", "MQTT_CLIENT_PASSWORD": "pw\n", "DATABASE_HOST": "\n", "DATABASE_NAME": "\n"}
        )
        mqtt, data = MqttSettings(), DataDatabaseSettings()
        self.assertEqual((mqtt.host, secret(mqtt.client_password)), ("broker", "pw"))
        self.assertEqual((data.host, data.name), (None, ""))
        self.assertTrue(is_set(data, "host"))

    def test_lists(self):
        """Lists are comma-separated, without the spaces around the items and without empty items."""
        os.environ.update({"DJANGO_ALLOWED_HOSTS": " kraken.example.com, ,localhost,", "MQTT_SUBSCRIBE_TOPICS": "a/#,"})
        self.assertEqual(DjangoSettings().django_allowed_hosts, ["kraken.example.com", "localhost"])
        self.assertEqual(DjangoSettings().django_csrf_trusted_origins, [])
        self.assertEqual(MqttSettings().subscribe_topics, ["a/#"])
        os.environ["DJANGO_ALLOWED_HOSTS"] = ""  # Not set: the default
        self.assertEqual(DjangoSettings().django_allowed_hosts, ["localhost", "127.0.0.1"])

    def test_secret_key_fallbacks(self):
        """The earlier secret keys are a comma-separated list, also from a secret file, and never shown."""
        self.assertEqual(DjangoSettings().django_secret_key_fallbacks, [])
        os.environ["DJANGO_SECRET_KEY_FALLBACKS"] = " earlier-key-1, ,earlier-key-2,\n"
        django = DjangoSettings()
        self.assertEqual(
            [secret(key) for key in django.django_secret_key_fallbacks], ["earlier-key-1", "earlier-key-2"]
        )
        self.assertNotIn("earlier-key", repr(django))
        with tempfile.TemporaryDirectory() as tmp_dir:
            file = Path(tmp_dir) / "fallbacks"
            file.write_text("from-file-1,from-file-2\n", encoding="utf-8")
            os.environ["DJANGO_SECRET_KEY_FALLBACKS_FILE"] = str(file)
            django = DjangoSettings()
        self.assertEqual([secret(key) for key in django.django_secret_key_fallbacks], ["from-file-1", "from-file-2"])
        self.assertNotIn("from-file", repr(django))

    def test_django_settings(self):
        """The settings of Django itself, with their defaults."""
        django = DjangoSettings()
        self.assertEqual(
            (django.django_debug, django.django_secure_cookies, django.kraken_url_prefix, django.tz),
            (False, None, "", "UTC"),
        )
        self.assertEqual(django.django_database_path, BASE_DIR / "data" / "webui.sqlite3")
        os.environ.update({"DJANGO_DEBUG": "true", "DJANGO_SECURE_COOKIES": "no", "KRAKEN_URL_PREFIX": "kraken/"})
        django = DjangoSettings()
        self.assertEqual(
            (django.django_debug, django.django_secure_cookies, django.kraken_url_prefix), (True, False, "/kraken")
        )

    def test_time_zone(self):
        """The time zone is one Django takes: an invalid one is reported like every other setting."""
        os.environ["TZ"] = "Europe/Berlin"
        self.assertEqual(DjangoSettings().tz, "Europe/Berlin")
        # Unknown, a POSIX time zone (valid for the C library, not for Django), a directory, and a path
        for invalid in ("Europe/Atlantis", "CET-1CEST", "Europe", "/etc/localtime"):
            os.environ["TZ"] = invalid
            with self.subTest(invalid), self.assertRaises(SettingsError) as context:
                load_settings(DjangoSettings)
            self.assertEqual(context.exception.errors, [("TZ", "Must be the name of a time zone, e.g. Europe/Berlin.")])

    def test_restore_size(self):
        """The largest backup file is a whole number of MB, at least one."""
        os.environ["KRAKEN_RESTORE_MAX_MB"] = "50"
        self.assertEqual(DjangoSettings().kraken_restore_max_mb, 50)
        for invalid in ("0", "2000", "1.5", "large"):
            os.environ["KRAKEN_RESTORE_MAX_MB"] = invalid
            with self.subTest(invalid), self.assertRaises(SettingsError) as context:
                load_settings(DjangoSettings)
            self.assertEqual([name for name, _ in context.exception.errors], ["KRAKEN_RESTORE_MAX_MB"])

    def test_log_level(self):
        """The log level is one of the levels, in any case."""
        os.environ["LOG_LEVEL"] = " warning "
        self.assertEqual(WebSettings().log_level, "WARNING")
        os.environ["LOG_LEVEL"] = "verbose"
        with self.assertRaises(SettingsError) as context:
            load_settings(WebSettings)
        self.assertEqual(
            context.exception.errors, [("LOG_LEVEL", "Must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL.")]
        )

    def test_load_environment(self):
        """All groups are read, in the order of SETTINGS."""
        loaded = load_environment()
        self.assertEqual([type(settings) for settings in loaded], list(SETTINGS))

    def test_startup_settings_are_not_read_again(self):
        """A group is returned as it was read at the start: a later change of .env or of a variable has no effect."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            dotenv = Path(tmp_dir) / ".env"
            dotenv.write_text("MQTT_HOST=broker-at-start\nLOG_LEVEL=WARNING\n", encoding="utf-8")
            with (
                mock.patch.dict(MqttSettings.model_config, {"env_file": dotenv}),
                mock.patch.dict(WebSettings.model_config, {"env_file": dotenv}),
            ):
                os.environ["DATABASE_HOST"] = "pg-at-start"
                loaded = load_environment()
                dotenv.write_text("MQTT_HOST=broker-later\nLOG_LEVEL=ERROR\n", encoding="utf-8")
                os.environ["DATABASE_HOST"] = "pg-later"
                self.assertEqual(startup_settings(MqttSettings).host, "broker-at-start")
                self.assertEqual(startup_settings(WebSettings).log_level, "WARNING")
                self.assertEqual(startup_settings(DataDatabaseSettings).host, "pg-at-start")
                self.assertEqual([startup_settings(model) for model in SETTINGS], list(loaded))
                # The next start reads the new values
                load_environment()
                self.assertEqual(startup_settings(MqttSettings).host, "broker-later")
                self.assertEqual(startup_settings(DataDatabaseSettings).host, "pg-later")

    def test_invalid_environment(self):
        """An invalid value stops the program with a message naming the variables, without their values."""
        os.environ.update({"REALTIME_HISTORY_SIZE": "many-secret", "DJANGO_DEBUG": "sometimes", "LOG_LEVEL": "loud"})
        with (
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as context,
        ):
            load_environment()
        self.assertEqual(context.exception.code, 1)
        output = stderr.getvalue()
        self.assertIn("ERROR:    Invalid settings:\n", output)
        self.assertIn("\n  DJANGO_DEBUG: Input should be a valid boolean, unable to interpret input\n", output)
        self.assertIn("\n  REALTIME_HISTORY_SIZE: Input should be a valid integer", output)
        self.assertIn("\n  LOG_LEVEL: Must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL.\n", output)
        self.assertNotIn("many-secret", output)
        self.assertNotIn("sometimes", output)

    def test_invalid_port(self):
        """A UVICORN_PORT that uvicorn cannot listen on, or that the health check would not find, stops the program."""
        cases = {
            "0": "Input should be greater than or equal to 1",
            "70000": "Input should be less than or equal to 65535",
        }
        for port, message in cases.items():
            os.environ["UVICORN_PORT"] = port
            with (
                self.subTest(port=port),
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
                self.assertRaises(SystemExit) as context,
            ):
                load_environment()
            self.assertEqual(context.exception.code, 1)
            self.assertIn(f"ERROR:    Invalid settings:\n  UVICORN_PORT: {message}\n", stderr.getvalue())

    def test_variable_source(self):
        """A variable set in the environment, also as a _FILE secret, comes from there; else from .env."""
        environment = "the environment, which wins over .env"
        self.assertEqual(variable_source("DJANGO_DEBUG", {"DJANGO_DEBUG"}), environment)
        self.assertEqual(variable_source("DJANGO_DEBUG", {"DJANGO_DEBUG_FILE"}), environment)
        self.assertEqual(variable_source("DJANGO_DEBUG", {"MQTT_HOST"}), ".env")

    def test_secret(self):
        """The value of a secret, None if not set."""
        os.environ["MQTT_CLIENT_PASSWORD"] = "hidden-pw"
        self.assertEqual(secret(MqttSettings().client_password), "hidden-pw")
        self.assertIsNone(secret(None))
