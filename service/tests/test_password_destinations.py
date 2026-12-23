"""A password is only sent to the server it was stored for (service.effective.PASSWORD_DESTINATIONS)."""

import os
from unittest import mock

from django.conf import settings
from django.test import override_settings
from django.urls import reverse

from core import ratelimit
from service.models import ServiceSettings
from service.tests.base import ApiTestCase
from service.tests.test_connection import FakeMqttClient
from service.validation import (
    PASSWORD_AGAIN,
    PASSWORD_LIMITED,
    PASSWORD_WRONG,
    InvalidValuesError,
    LockedFieldsError,
    clean_values,
)

SETTINGS_URL = reverse("service:settings")
TEST_URL = reverse("service:test")


def confirm(**passwords):
    """The passwords entered to use another server."""
    return {"confirm_passwords": passwords}


class PasswordAgainTests(ApiTestCase):
    """Another server of a stored password requires the password again."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        patcher = mock.patch("service.views.apply_settings")
        patcher.start()
        self.addCleanup(patcher.stop)

    def store(self, **values):
        """Store values on the settings page (the signal of the save replaces the cached values)."""
        ServiceSettings.objects.create(**values)

    def assert_password_again(self, data, password):
        """`data` is rejected with the error on the password field."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values(data)
        self.assertEqual(context.exception.errors, {password: [PASSWORD_AGAIN]})

    def test_every_server(self):
        """The host of every server with a stored password; for SMTP also its port and its encryption."""
        self.store(
            config_db_password="pw",
            data_db_password="pw",
            mqtt_hosts="broker",
            mqtt_password="pw",
            email_host="smtp+ssl://smtp.example.com",
            email_password="pw",
        )
        self.assert_password_again({"config_db_host": "mongodb://other"}, "config_db_password")
        self.assert_password_again({"data_db_host": "other"}, "data_db_password")
        self.assert_password_again({"mqtt_hosts": "broker,other"}, "mqtt_password")
        self.assert_password_again({"mqtt_hosts": "mqtts://broker"}, "mqtt_password")
        self.assert_password_again({"mqtt_hosts": None}, "mqtt_password")  # Back to the default broker
        self.assert_password_again({"email_host": "smtp+ssl://smtp.other.example"}, "email_password")
        self.assert_password_again({"email_host": "smtp+ssl://smtp.example.com:2465"}, "email_password")
        self.assert_password_again({"email_host": "smtp://smtp.example.com"}, "email_password")  # Unencrypted

    def test_allowed(self):
        """The same server, a new or cleared password, and servers without a stored password."""
        self.store(mqtt_hosts="broker", mqtt_password="pw", email_host="smtp+ssl://smtp.example.com")
        self.assertEqual(clean_values({"mqtt_hosts": "broker"}), {"mqtt_hosts": "broker"})
        self.assertEqual(clean_values({"mqtt_hosts": "other", "mqtt_password": "pw"})["mqtt_password"], "pw")
        self.assertEqual(clean_values({"mqtt_hosts": "other", "mqtt_password": None})["mqtt_password"], None)
        self.assertEqual(
            clean_values({"email_host": "smtp+ssl://smtp.other.example"}),
            {"email_host": "smtp+ssl://smtp.other.example"},
        )
        self.assertEqual(clean_values({"mqtt_username": "user"}), {"mqtt_username": "user"})

    def test_confirm(self):
        """The stored password entered again is compared; it stays stored as it is and is not returned."""
        self.store(mqtt_hosts="broker", mqtt_password="pw")
        self.assertEqual(clean_values({"mqtt_hosts": "other", **confirm(mqtt_password="pw")}), {"mqtt_hosts": "other"})
        with self.assertLogs("service.validation", "WARNING") as logs:
            for wrong in ("guess", 42):
                with self.assertRaises(InvalidValuesError) as context:
                    clean_values({"mqtt_hosts": "other", **confirm(mqtt_password=wrong)})
                self.assertEqual(context.exception.errors, {"mqtt_password": [PASSWORD_WRONG]})
        self.assertEqual(
            logs.output[0],
            "WARNING:service.validation:service: wrong password of mqtt_password entered to use another host",
        )
        self.assertNotIn("guess", "".join(logs.output))
        self.assert_password_again({"mqtt_hosts": "other", **confirm(mqtt_password="")}, "mqtt_password")
        # Without another server, the entered password is not checked
        self.assertEqual(clean_values({"mqtt_topics": "a/#", **confirm(mqtt_password="guess")}), {"mqtt_topics": "a/#"})
        self.assertEqual(clean_values({"mqtt_topics": "a/#", "confirm_passwords": None}), {"mqtt_topics": "a/#"})

    def test_confirm_invalid(self):
        """The entered passwords are an object of known passwords."""
        for value, message in (
            ([], "Must be an object."),
            ({"mqtt_password": "pw", "nope": "x", "mqtt_topics": "x"}, "Unknown password: mqtt_topics, nope."),
            # In natural order: numbers by their value, case-insensitively, ties by the name
            ({"pw10": "x", "PW2": "x", "pw2": "x", "pw1": "x"}, "Unknown password: pw1, PW2, pw2, pw10."),
        ):
            with self.assertRaises(InvalidValuesError) as context:
                clean_values({"mqtt_topics": "a/#", "confirm_passwords": value})
            self.assertEqual(context.exception.errors, {"confirm_passwords": [message]})

    def test_limited(self):
        """After 10 attempts within 15 minutes even the right password is refused, so it cannot be guessed."""
        self.store(mqtt_hosts="broker", mqtt_password="pw")
        with self.assertLogs("service.validation", "WARNING") as logs:
            for _ in range(10):
                with self.assertRaises(InvalidValuesError):
                    clean_values({"mqtt_hosts": "other", **confirm(mqtt_password="guess")})
            with self.assertRaises(InvalidValuesError) as context:
                clean_values({"mqtt_hosts": "other", **confirm(mqtt_password="pw")})
        self.assertEqual(context.exception.errors, {"mqtt_password": [PASSWORD_LIMITED]})
        self.assertEqual(
            logs.output[-1],
            "WARNING:service.validation:service: too many attempts to confirm the password of mqtt_password for another"
            " host",
        )

    def test_host_url_with_password(self):
        """A new host URL with its own password does not use the stored one; one without it does."""
        self.store(config_db_password="pw", data_db_password="pw")
        self.assertIn("config_db_host", clean_values({"config_db_host": "mongodb://kraken:new@other"}))
        self.assertIn("data_db_host", clean_values({"data_db_host": "postgres://kraken:new@other/db"}))
        self.assert_password_again({"data_db_host": "postgres://kraken@other/db"}, "data_db_password")

    def test_other_errors_first(self):
        """Invalid values are reported without the check of the servers."""
        self.store(mqtt_password="pw")
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"mqtt_hosts": "bad host"})
        self.assertEqual(list(context.exception.errors), ["mqtt_hosts"])

    def test_save(self):
        """A save with another host and without the password is refused; nothing is stored."""
        self.store(mqtt_hosts="broker", mqtt_password="pw")
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"mqtt_password": [PASSWORD_AGAIN]})
        self.assertEqual(ServiceSettings.objects.get().mqtt_hosts, "broker")
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other", **confirm(mqtt_password="wrong")})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"mqtt_password": [PASSWORD_WRONG]})
        # The right password: the stored one is kept for the new host
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other", **confirm(mqtt_password="pw")})
        self.assertEqual(response.status_code, 200)
        stored = ServiceSettings.objects.get()
        self.assertEqual((stored.mqtt_hosts, stored.mqtt_password), ("other", "pw"))
        # A new password is stored with the change, without a confirmation
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "third", "mqtt_password": "new-pw"})
        self.assertEqual(response.status_code, 200)
        stored = ServiceSettings.objects.get()
        self.assertEqual((stored.mqtt_hosts, stored.mqtt_password), ("third", "new-pw"))

    def test_connection_test(self):
        """A test of another host without the password is refused before connecting; the same host is tested."""
        self.store(mqtt_hosts="broker", mqtt_password="pw")
        FakeMqttClient.instances.clear()
        with mock.patch("service.connection.aiomqtt.Client", FakeMqttClient):
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": "other"}})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["details"], {"mqtt_password": [PASSWORD_AGAIN]})
            self.assertEqual(FakeMqttClient.instances, [])  # The other server was never contacted
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": "broker"}})
            self.assertTrue(response.json()["ok"])
            overrides = {"mqtt_hosts": "other", **confirm(mqtt_password="wrong")}
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": overrides})
            self.assertEqual(response.json()["details"], {"mqtt_password": [PASSWORD_WRONG]})
            overrides = {"mqtt_hosts": "other", **confirm(mqtt_password="pw")}
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": overrides})
        self.assertTrue(response.json()["ok"])
        self.assertEqual([client.kwargs["password"] for client in FakeMqttClient.instances], ["pw", "pw"])
        self.assertEqual(FakeMqttClient.instances[1].kwargs["hostname"], "other")


class EnvironmentPasswordTests(ApiTestCase):
    """A password set in the environment has to be entered, and must match, to use another host."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        environ = mock.patch.dict(os.environ, {"MQTT_CLIENT_PASSWORD": "env-pw"})
        environ.start()
        self.addCleanup(environ.stop)
        patcher = mock.patch("service.views.apply_settings")
        patcher.start()
        self.addCleanup(patcher.stop)

    def errors(self, data):
        """The errors of `data` by field."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values(data)
        return context.exception.errors

    def test_describe(self):
        """The password names the settings of its server; the host is not locked."""
        fields = {field["name"]: field for field in self.client.get(SETTINGS_URL).json()["fields"]}
        self.assertEqual(fields["mqtt_password"]["sent_to"], ["mqtt_hosts"])
        self.assertEqual(fields["email_password"]["sent_to"], ["email_host"])
        self.assertIsNone(fields["mqtt_hosts"]["sent_to"])
        self.assertFalse(fields["mqtt_hosts"]["locked"])

    def test_confirm(self):
        """Another host needs the password of the environment; the password is not returned, so not stored."""
        self.assertEqual(
            self.errors({"mqtt_hosts": "other"}),
            {"mqtt_password": ["Enter the password set in MQTT_CLIENT_PASSWORD to use another host."]},
        )
        self.assertEqual(
            self.errors({"mqtt_hosts": "other", **confirm(mqtt_password="")}),
            {"mqtt_password": ["Enter the password set in MQTT_CLIENT_PASSWORD to use another host."]},
        )
        with self.assertLogs("service.validation", "WARNING") as logs:
            self.assertEqual(
                self.errors({"mqtt_hosts": "other", **confirm(mqtt_password="guess")}),
                {"mqtt_password": ["The password does not match the one set in MQTT_CLIENT_PASSWORD."]},
            )
            self.errors({"mqtt_hosts": "other", **confirm(mqtt_password=42)})
        self.assertEqual(
            logs.output[0],
            "WARNING:service.validation:service: wrong password of MQTT_CLIENT_PASSWORD entered to use another host",
        )
        self.assertNotIn("guess", "".join(logs.output))
        self.assertEqual(
            clean_values({"mqtt_hosts": "other", **confirm(mqtt_password="env-pw")}), {"mqtt_hosts": "other"}
        )
        self.assertEqual(clean_values({"mqtt_hosts": None}), {"mqtt_hosts": None})  # The same (default) broker

    def test_password_is_locked(self):
        """The password of the environment cannot be sent as a value, also not with another server."""
        with self.assertRaises(LockedFieldsError):
            clean_values({"mqtt_password": "env-pw"})
        with self.assertRaises(LockedFieldsError):
            clean_values({"mqtt_hosts": "other", "mqtt_password": "env-pw"})

    def test_limited(self):
        """After 10 attempts within 15 minutes even the right password is refused, so it cannot be guessed."""
        with self.assertLogs("service.validation", "WARNING") as logs:
            for _ in range(10):
                self.errors({"mqtt_hosts": "other", **confirm(mqtt_password="guess")})
            self.assertEqual(
                self.errors({"mqtt_hosts": "other", **confirm(mqtt_password="env-pw")}),
                {
                    "mqtt_password": [
                        "Too many attempts to enter the password set in MQTT_CLIENT_PASSWORD. Try again later."
                    ]
                },
            )
        self.assertIn("too many attempts", logs.output[-1])

    def test_save_and_test(self):
        """The API: a save and a connection test with another host need the password; it is not stored."""
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("mqtt_password", response.json()["details"])
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other", **confirm(mqtt_password="env-pw")})
        self.assertEqual(response.status_code, 200)
        stored = ServiceSettings.objects.get()
        self.assertEqual((stored.mqtt_hosts, stored.mqtt_password), ("other", None))
        FakeMqttClient.instances.clear()
        with mock.patch("service.connection.aiomqtt.Client", FakeMqttClient):
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": "third"}})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(FakeMqttClient.instances, [])  # The other server was never contacted
            response = self.send(
                "post",
                TEST_URL,
                {"target": "mqtt", "overrides": {"mqtt_hosts": "third", **confirm(mqtt_password="env-pw")}},
            )
        self.assertTrue(response.json()["ok"])
        self.assertEqual(FakeMqttClient.instances[0].kwargs["password"], "env-pw")

    def test_settings_file_default(self):
        """A password of the settings file, which the settings page does not manage, is not checked."""
        del os.environ["MQTT_CLIENT_PASSWORD"]
        with override_settings(KRAKEN_MQTT={**settings.KRAKEN_MQTT, "password": "file-pw"}):
            self.assertEqual(clean_values({"mqtt_hosts": "other"}), {"mqtt_hosts": "other"})
