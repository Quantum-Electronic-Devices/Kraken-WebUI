"""
Tests of config.settings_sources, the settings read from environment variables, secret files and a .env file.

The module is shared with the Kraken sensor daemon. These are its tests (tests/test_settings_sources.py of the daemon),
written for the test runner of Django instead of pytest. Keep them in step with the daemon.
"""

import os
import tempfile
from pathlib import Path
from typing import Self
from unittest import mock

from django.test import SimpleTestCase
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from config.settings_sources import (
    EnvSettings,
    FileSecretsSource,
    SettingsError,
    env_name,
    is_set,
    load_settings,
    read_settings,
)


class BrokerSettings(EnvSettings):
    """A group of settings with a prefix, an optional login and a password."""

    model_config = SettingsConfigDict(env_prefix="BROKER_")

    host: str
    port: int = 1883
    user: str | None = None
    password: SecretStr | None = None


class GadgetSettings(EnvSettings):
    """A group of settings without a prefix, with an alias and a check of several fields."""

    model_config = SettingsConfigDict(title="GADGET_*")

    gadget_name: str = Field(default="gadget", validation_alias="GADGET_LABEL", max_length=100)
    gadget_size: int = 1
    gadget_limit: int = 10

    @model_validator(mode="after")
    def validate_size(self) -> Self:
        """The size must not exceed the limit."""
        if self.gadget_size > self.gadget_limit:
            raise ValueError("GADGET_SIZE must not exceed GADGET_LIMIT.")
        return self


class UntitledSettings(GadgetSettings):
    """The same check, but without a title."""

    model_config = SettingsConfigDict(title=None)


class CaseSensitiveSettings(EnvSettings):
    """Settings, whose variables must be written exactly."""

    model_config = SettingsConfigDict(env_prefix="BROKER_", case_sensitive=True)

    USER: str | None = None


def _no_files() -> set[tuple[str, str, str]]:
    """No secret files reported yet, see FileSecretsSource._reported."""
    return set()


class SettingsSourcesTests(SimpleTestCase):
    """The settings read from environment variables, secret files and a .env file."""

    def setUp(self):
        """No .env file and no variables of the tests, unless a test sets them. The reported files are forgotten."""
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with  # removed by the cleanup
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)
        cwd = os.getcwd()
        os.chdir(self.tmp_path)
        self.addCleanup(os.chdir, cwd)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("HOST", "PORT", "USER", "PASSWORD"):
            os.environ.pop(f"BROKER_{name}", None)
            os.environ.pop(f"BROKER_{name}_FILE", None)
        for name in ("GADGET_LABEL", "GADGET_SIZE", "GADGET_LIMIT"):
            os.environ.pop(name, None)
        reported = mock.patch.object(FileSecretsSource, "_reported", _no_files())
        reported.start()
        self.addCleanup(reported.stop)
        os.environ["BROKER_HOST"] = "broker.example"

    def test_the_settings_are_read_from_the_environment(self):
        """A field is read from the variable named after the prefix and the field, case-insensitively."""
        os.environ["BROKER_PORT"] = "8883"
        os.environ["broker_user"] = "kraken"

        settings = read_settings(BrokerSettings)

        self.assertEqual(
            (settings.host, settings.port, settings.user, settings.password), ("broker.example", 8883, "kraken", None)
        )

    def test_a_secret_file_is_preferred(self):
        """A secret file (NAME_FILE) is preferred over NAME. Its line break at the end is dropped."""
        for content in ("from the file\n", "from the file\r\n", "from the file"):
            (self.tmp_path / "password").write_text(content, encoding="utf-8", newline="")
            os.environ["BROKER_PASSWORD"] = "from the environment"
            os.environ["BROKER_PASSWORD_FILE"] = str(self.tmp_path / "password")

            settings = read_settings(BrokerSettings)

            assert settings.password is not None
            self.assertEqual(settings.password.get_secret_value(), "from the file", content)

    def test_a_secret_file_is_read_every_time(self):
        """The files are not cached, so that a changed secret is used, when the settings are loaded again."""
        secret = self.tmp_path / "password"
        secret.write_text("first", encoding="utf-8")
        os.environ["BROKER_PASSWORD_FILE"] = str(secret)
        first = read_settings(BrokerSettings).password
        secret.write_text("second", encoding="utf-8")
        second = read_settings(BrokerSettings).password

        assert first is not None and second is not None
        self.assertEqual((first.get_secret_value(), second.get_secret_value()), ("first", "second"))

    def test_a_secret_file_that_cannot_be_read_is_ignored(self):
        """A file, that cannot be read, is reported once, and NAME or the default is used instead. Kraken goes on."""
        reasons = {
            "missing": "No such file or directory",
            "directory": "Is a directory",
            "not utf-8": "UnicodeDecodeError",
        }
        for case, reason in reasons.items():
            with self.subTest(case), mock.patch.object(FileSecretsSource, "_reported", _no_files()):
                path = self.tmp_path / case
                if case == "directory":
                    path.mkdir()
                elif case == "not utf-8":
                    path.write_bytes(b"\xff\xfe")
                os.environ["BROKER_USER_FILE"] = str(path)
                os.environ["BROKER_PASSWORD_FILE"] = str(path)
                os.environ["BROKER_USER"] = "kraken"

                with self.assertLogs("config.settings_sources", "WARNING") as logs:
                    first, second = read_settings(BrokerSettings), read_settings(BrokerSettings)

                self.assertEqual((first.user, first.password, second.user), ("kraken", None, "kraken"))
                self.assertEqual(
                    [record.getMessage() for record in logs.records],
                    [
                        f"Ignoring BROKER_USER_FILE: cannot read {path} ({reason}). Using BROKER_USER instead, if set.",
                        f"Ignoring BROKER_PASSWORD_FILE: cannot read {path} ({reason}). Using BROKER_PASSWORD instead, "
                        "if set.",
                    ],
                )

    def test_an_empty_value_is_not_set(self):
        """An empty value, or an empty secret file, means "not set": the default is used, and is_set() is False."""
        (self.tmp_path / "empty").write_text("\n", encoding="utf-8")
        os.environ["BROKER_USER"] = ""
        os.environ["BROKER_PORT"] = ""
        os.environ["BROKER_PASSWORD_FILE"] = str(self.tmp_path / "empty")

        settings = read_settings(BrokerSettings)

        self.assertEqual((settings.user, settings.port, settings.password), (None, 1883, None))
        self.assertFalse(any(is_set(settings, name) for name in ("user", "port", "password")))
        self.assertTrue(is_set(settings, "host"))

    def test_a_setting_equal_to_its_default_is_set(self):
        """A setting given explicitly is set, even if it has the value of the default, e.g. to lock it on a page."""
        os.environ["BROKER_PORT"] = "1883"

        self.assertTrue(is_set(read_settings(BrokerSettings), "port"))

    def test_the_settings_are_read_from_a_dotenv_file(self):
        """Variables, and the paths of secret files, are also read from a .env file. The environment wins."""
        (self.tmp_path / "password").write_text("from the file", encoding="utf-8")
        (self.tmp_path / ".env").write_text(
            f"BROKER_USER=from the dotenv file\nBROKER_PORT=1\nBROKER_PASSWORD_FILE={self.tmp_path / 'password'}\n",
            encoding="utf-8",
        )
        os.environ["BROKER_PORT"] = "2"

        settings = read_settings(BrokerSettings)

        self.assertEqual((settings.user, settings.port), ("from the dotenv file", 2))
        assert settings.password is not None
        self.assertEqual(settings.password.get_secret_value(), "from the file")

    def test_the_variables_of_case_sensitive_settings(self):
        """Settings may require the exact names of the variables, also of the secret files."""
        (self.tmp_path / "user").write_text("from the file", encoding="utf-8")
        os.environ["broker_USER_FILE"] = str(self.tmp_path / "user")
        self.assertIsNone(read_settings(CaseSensitiveSettings).USER)

        os.environ["BROKER_USER_FILE"] = str(self.tmp_path / "user")
        self.assertEqual(read_settings(CaseSensitiveSettings).USER, "from the file")

    def test_the_secret_file_source_without_a_dotenv_file(self):
        """The source of the secret files can be used on its own, without a .env file."""
        (self.tmp_path / ".env").write_text(f"BROKER_USER_FILE={self.tmp_path / 'user'}\n", encoding="utf-8")
        (self.tmp_path / "user").write_text("from the file", encoding="utf-8")

        self.assertFalse(FileSecretsSource(BrokerSettings)())
        os.environ["BROKER_USER_FILE"] = str(self.tmp_path / "user")
        self.assertEqual(FileSecretsSource(BrokerSettings)(), {"user": "from the file"})

    def test_a_password_is_never_shown(self):
        """A SecretStr is masked in the representation of the settings, e.g. in a log or a traceback."""
        os.environ["BROKER_PASSWORD"] = "hidden-pw"

        settings = read_settings(BrokerSettings)

        self.assertNotIn("hidden-pw", repr(settings))
        self.assertNotIn("hidden-pw", str(settings))
        assert settings.password is not None
        self.assertEqual(settings.password.get_secret_value(), "hidden-pw")

    def test_the_names_of_the_variables(self):
        """The variable of a field is its alias, or the prefix and the name of the field, in upper case."""
        self.assertEqual(env_name(BrokerSettings, "user"), "BROKER_USER")
        self.assertEqual(env_name(GadgetSettings, "gadget_name"), "GADGET_LABEL")
        self.assertEqual(env_name(GadgetSettings, "gadget_size"), "GADGET_SIZE")

    def test_an_alias_is_read(self):
        """A field with an alias is read from the variable of the alias."""
        os.environ["GADGET_LABEL"] = "Bench gadget"

        self.assertEqual(read_settings(GadgetSettings).gadget_name, "Bench gadget")

    def test_the_groups_of_settings_are_loaded_together(self):
        """All groups are returned in the order of the classes."""
        os.environ["GADGET_SIZE"] = "3"

        broker, gadget = load_settings(BrokerSettings, GadgetSettings)

        self.assertIsInstance(broker, BrokerSettings)
        self.assertEqual(broker.host, "broker.example")
        self.assertIsInstance(gadget, GadgetSettings)
        self.assertEqual(gadget.gadget_size, 3)

    def test_all_errors_are_reported_at_once(self):
        """
        The errors of all groups are reported together, by the names of the variables, without their values. An error
        of several fields is labelled with the title of the group, or its name.
        """
        del os.environ["BROKER_HOST"]
        os.environ["BROKER_PORT"] = "hidden-pw"
        os.environ["GADGET_SIZE"] = "11"

        with self.assertRaises(SettingsError) as error:
            load_settings(BrokerSettings, GadgetSettings, UntitledSettings)

        self.assertEqual(
            error.exception.errors,
            [
                ("BROKER_HOST", "not set"),
                ("BROKER_PORT", "Input should be a valid integer, unable to parse string as an integer"),
                ("GADGET_*", "GADGET_SIZE must not exceed GADGET_LIMIT."),
                ("UntitledSettings", "GADGET_SIZE must not exceed GADGET_LIMIT."),
            ],
        )
        self.assertEqual(str(error.exception).splitlines()[:2], ["Invalid settings:", "  BROKER_HOST: not set"])
        self.assertNotIn("hidden-pw", str(error.exception))

    def test_an_invalid_value_of_an_alias_is_reported_by_its_variable(self):
        """pydantic reports an error of a field with an alias by the alias. It is the name of the variable."""
        os.environ["GADGET_LABEL"] = "x" * 101

        with self.assertRaises(SettingsError) as error:
            load_settings(GadgetSettings)

        self.assertEqual(error.exception.errors, [("GADGET_LABEL", "String should have at most 100 characters")])

    def test_plain_settings_of_pydantic_can_be_loaded(self):
        """load_settings() also takes settings, that are not derived from EnvSettings."""

        class PlainSettings(BaseSettings):
            """Settings with the defaults of pydantic-settings"""

            broker_host: str

        (plain,) = load_settings(PlainSettings)

        self.assertEqual(plain.broker_host, "broker.example")
