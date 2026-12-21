"""Tests of the effective settings while the server runs: the environment is the one of its start."""

import os
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase

from config.env_models import SETTINGS, load_environment
from config.tests.helpers import keep_startup_settings
from service import effective


class StartupEnvironmentTests(TestCase):
    """The environment is read when the server starts: a change of ``.env`` at runtime changes no setting."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"DJANGO_DEBUG": "true"}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        keep_startup_settings(self)
        effective.invalidate()
        self.addCleanup(effective.invalidate)
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        self.dotenv = Path(directory.name) / ".env"
        for model in SETTINGS:
            patcher = mock.patch.dict(model.model_config, {"env_file": self.dotenv})
            patcher.start()
            self.addCleanup(patcher.stop)

    def start(self, **variables):
        """Write the .env file and read the environment like a starting server."""
        self.write(**variables)
        load_environment()

    def write(self, **variables):
        """Write the .env file."""
        self.dotenv.write_text("".join(f"{name}={value}\n" for name, value in variables.items()), encoding="utf-8")

    def test_changed_dotenv_has_no_effect_until_the_next_start(self):
        """Every group keeps the values of the start, also what the settings page shows as locked."""
        at_start = {
            "CONFIG_DATABASE_HOST": "mongodb://config-at-start",
            "DATABASE_HOST": "pg-at-start",
            "MQTT_HOST": "broker-at-start",
            "SMTP_HOST": "smtp://mail-at-start.example.com",
            "DJANGO_SESSION_DAYS": "7",
        }
        self.start(**at_start)
        self.write(
            CONFIG_DATABASE_HOST="mongodb://config-later",
            MQTT_HOST="broker-later",
            SMTP_HOST="smtp://mail-later.example.com",
            DJANGO_SESSION_DAYS="8",
            LOG_LEVEL="ERROR",
        )

        def seen():
            return (
                effective.config_database_settings()["host"],
                effective.data_database_settings()["host"],
                effective.mqtt_settings()["hosts"],
                effective.email_settings()["host"],
                effective.value("session_days"),
                {field["env_var"] for field in effective.describe() if field["locked"]},
                effective.is_locked("data_db_host"),
                effective.is_locked("log_level"),
            )

        expected = (
            "mongodb://config-at-start",
            "pg-at-start",
            "broker-at-start",
            "mail-at-start.example.com",
            7,
            set(at_start),
            True,
            False,
        )
        self.assertEqual(seen(), expected)
        # The next start takes the new file: the removed variable is not locked anymore, the added one is
        load_environment()
        self.assertEqual(effective.mqtt_settings()["hosts"], "broker-later")
        self.assertEqual(effective.email_settings()["host"], "mail-later.example.com")
        self.assertFalse(effective.is_locked("data_db_host"))
        self.assertTrue(effective.is_locked("log_level"))

    def test_changed_secret_file_has_no_effect_until_the_next_start(self):
        """A secret file is read with the environment, not at every use."""
        secret_file = self.dotenv.with_name("mqtt_password")
        secret_file.write_text("pw-at-start\n", encoding="utf-8")
        self.start(MQTT_CLIENT_PASSWORD_FILE=secret_file)
        secret_file.write_text("pw-later\n", encoding="utf-8")
        self.assertEqual(effective.mqtt_settings()["password"], "pw-at-start")
        load_environment()
        self.assertEqual(effective.mqtt_settings()["password"], "pw-later")
