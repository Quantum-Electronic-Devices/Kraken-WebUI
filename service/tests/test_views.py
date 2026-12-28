"""Tests of the settings API: permissions, reading, changing, applying and connection tests."""

import asyncio
import contextlib
import json
import logging
import os
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse

from core import ratelimit
from service.models import ServiceSettings
from service.tests.base import PASSWORD, ApiTestCase
from service.tests.fake_postgres import FakeServer
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, DEFAULT_DATA_DATABASE, DEFAULT_MQTT, DEFAULT_WEB
from service.tests.test_connection import FakeMongoClient, FakeMqttClient

SETTINGS_URL = reverse("service:settings")
TEST_URL = reverse("service:test")
TEST_EMAIL_URL = reverse("service:test-email")
USERS_URL = reverse("service:users")


class PermissionTests(ApiTestCase):
    """Every endpoint is restricted to admins."""

    def endpoints(self):
        """Every method of every endpoint with a harmless body."""
        user_url = reverse("service:user", args=[self.viewer.pk])
        return [
            ("get", SETTINGS_URL, None),
            ("patch", SETTINGS_URL, {}),
            ("post", TEST_URL, {"target": "nope"}),
            ("post", TEST_EMAIL_URL, {"extra": 1}),
            ("get", USERS_URL, None),
            ("post", USERS_URL, {}),
            ("patch", user_url, {"unknown": 1}),
            ("delete", user_url, None),
        ]

    def request(self, method, url, data):
        """Send the request with the test client."""
        if method == "get":
            return self.client.get(url)
        return self.send(method, url, data)

    def test_matrix(self):
        """Anonymous users get 401, viewers and editors 403, admins pass."""
        for user, expected in ((None, 401), (self.viewer, 403), (self.editor, 403)):
            self.client.logout()
            if user is not None:
                self.client.force_login(user)
            for method, url, data in self.endpoints():
                response = self.request(method, url, data)
                self.assertEqual(response.status_code, expected, (user, method, url))
                self.assertIn("error", response.json())
        self.assertTrue(get_user_model().objects.filter(pk=self.viewer.pk).exists())
        self.client.force_login(self.admin)
        for method, url, data in self.endpoints():
            response = self.request(method, url, data)
            self.assertNotIn(response.status_code, (401, 403), (method, url))

    def test_methods(self):
        """Other methods are not allowed."""
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(SETTINGS_URL).status_code, 405)
        self.assertEqual(self.client.get(TEST_URL).status_code, 405)
        self.assertEqual(self.client.delete(USERS_URL).status_code, 405)
        self.assertEqual(self.client.get(reverse("service:user", args=[self.admin.pk])).status_code, 405)

    def test_csrf(self):
        """Writes without a CSRF token are rejected, with the token they are accepted."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        with mock.patch("service.views.apply_settings") as apply_settings:
            response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "broker"}, client=client)
            self.assertEqual(response.status_code, 403)
            self.assertIn("rejected by the CSRF protection (CSRF cookie not set.)", response.json()["error"])
            response = self.send("post", USERS_URL, {"username": "x", "password": PASSWORD}, client=client)
            self.assertEqual(response.status_code, 403)
            self.assertFalse(ServiceSettings.objects.exists())

            client.get(reverse("web:topology"))  # Sets the CSRF cookie
            token = client.cookies[settings.CSRF_COOKIE_NAME].value
            response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "broker"}, client=client, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 200)
            response = self.send(
                "post", USERS_URL, {"username": "x", "password": PASSWORD}, client=client, HTTP_X_CSRFTOKEN=token
            )
            self.assertEqual(response.status_code, 201)
        apply_settings.assert_awaited_once_with(["mqtt_hosts"])

    def test_header_role(self):
        """The pages know the role of the user."""
        for user, role in ((self.viewer, "viewer"), (self.editor, "editor"), (self.admin, "admin")):
            self.client.force_login(user)
            response = self.client.get(reverse("web:live"))
            self.assertEqual(response.context["user_role"], role)


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE, KRAKEN_MQTT=DEFAULT_MQTT)
class SettingsTests(ApiTestCase):
    """Reading and changing the settings."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        patcher = mock.patch("service.views.apply_settings")
        self.apply_settings = patcher.start()
        self.addCleanup(patcher.stop)

    def fields(self, body):
        """The fields of a settings body by name."""
        return {field["name"]: field for field in body["fields"]}

    def test_get(self):
        """The fields, the read-only startup settings and who changed the settings last."""
        response = self.client.get(SETTINGS_URL)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"fields", "environment_only", "updated_at", "updated_by", "revision"})
        self.assertIsNone(body["updated_at"])
        self.assertEqual(body["revision"], "initial")
        self.assertIsNone(body["updated_by"])
        fields = self.fields(body)
        self.assertEqual(fields["mqtt_hosts"]["value"], "default-broker")
        self.assertEqual(fields["mqtt_hosts"]["source"], "default")
        environment = body["environment_only"]
        self.assertEqual(
            set(environment),
            {
                "debug",
                "allowed_hosts",
                "csrf_trusted_origins",
                "secure_cookies",
                "secret_key_configured",
                "database_path",
                "version",
            },
        )
        self.assertFalse(environment["secret_key_configured"])
        self.assertIsInstance(environment["allowed_hosts"], list)

    def test_revision(self):
        """A save based on an older revision (If-Match) is refused with the current settings, which are not changed."""
        initial = self.client.get(SETTINGS_URL).json()["revision"]
        response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 50}, HTTP_IF_MATCH=f'"{initial}"')
        self.assertEqual(response.status_code, 200)
        saved = response.json()
        self.assertEqual(saved["revision"], saved["updated_at"])
        # Another save based on the initial settings
        self.apply_settings.reset_mock()
        response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 60}, HTTP_IF_MATCH=initial)
        self.assertEqual(response.status_code, 412)
        self.assertEqual(response.json()["error"], "The settings were changed by someone else.")
        self.assertEqual(response.json()["details"], saved)
        self.assertEqual(ServiceSettings.objects.get().realtime_history_size, 50)
        self.apply_settings.assert_not_called()
        # Based on the current revision, the quotes are optional
        response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 60}, HTTP_IF_MATCH=saved["revision"])
        self.assertEqual(response.status_code, 200)
        # A weak tag, as sent back after a proxy compressed the response, counts like the strong one
        current = response.json()["revision"]
        response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 65}, HTTP_IF_MATCH=f'W/"{current}"')
        self.assertEqual((response.status_code, ServiceSettings.objects.get().realtime_history_size), (200, 65))
        # Without the header the values are stored regardless
        response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 70})
        self.assertEqual((response.status_code, ServiceSettings.objects.get().realtime_history_size), (200, 70))

    async def test_saves_are_queued(self):
        """Saves at the same moment are applied one after the other; one based on an outdated revision is refused."""
        steps = []

        async def apply_settings(changed):
            steps.append(("start", changed))
            await asyncio.sleep(0.01)
            steps.append(("end", changed))

        self.apply_settings.side_effect = apply_settings
        await self.async_client.aforce_login(self.admin)
        revision = (await self.async_client.get(SETTINGS_URL)).json()["revision"]

        async def save(data, **extra):
            body = json.dumps(data)
            return await self.async_client.patch(SETTINGS_URL, data=body, content_type="application/json", **extra)

        # Two saves based on the same revision at the same moment: whichever reaches the queue first is stored, the
        # other one is checked against the new revision and refused
        first, second = await asyncio.gather(
            save({"realtime_history_size": 50}, headers={"If-Match": revision}),
            save({"mqtt_topics": "lab/#"}, headers={"If-Match": revision}),
        )
        self.assertEqual(sorted([first.status_code, second.status_code]), [200, 412])
        stored = ["realtime_history_size"] if first.status_code == 200 else ["mqtt_topics"]
        # Two saves without If-Match at the same moment: both are stored. (Not in the same gather as the two above: a
        # save without If-Match that comes first changes the revision, and both of them would be refused.)
        third, fourth = await asyncio.gather(save({"config_db_timeout": 2.5}), save({"data_db_timeout": 4.0}))
        self.assertEqual([third.status_code, fourth.status_code], [200, 200])
        # Applied one after the other, never overlapping
        self.assertEqual([step for step, _ in steps], ["start", "end"] * 3)
        self.assertEqual(
            [changed for step, changed in steps if step == "start"],
            [changed for step, changed in steps if step == "end"],
        )
        self.assertEqual(steps[0][1], stored)
        self.assertCountEqual([steps[2][1], steps[4][1]], [["config_db_timeout"], ["data_db_timeout"]])

    async def test_save_is_applied_after_the_browser_left(self):
        """A save whose request is cancelled while the values are stored is applied all the same."""
        applied = asyncio.Event()

        async def apply_settings(_changed):
            await asyncio.sleep(0.01)
            applied.set()

        self.apply_settings.side_effect = apply_settings
        await self.async_client.aforce_login(self.admin)
        body = json.dumps({"realtime_history_size": 50})
        request = asyncio.ensure_future(
            self.async_client.patch(SETTINGS_URL, data=body, content_type="application/json")
        )
        while not self.apply_settings.called:
            await asyncio.sleep(0)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(applied.wait(), 5)
        self.assertEqual((await ServiceSettings.objects.aget()).realtime_history_size, 50)

    def test_secret_key_is_never_returned(self):
        """Only whether a secret key is configured is returned."""
        with mock.patch.dict(os.environ, {"DJANGO_SECRET_KEY": "very-secret-key"}):
            response = self.client.get(SETTINGS_URL)
        self.assertTrue(response.json()["environment_only"]["secret_key_configured"])
        self.assertNotContains(response, "very-secret-key")

    def test_patch(self):
        """Changed values are stored, applied and logged; the new settings are returned."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send(
                "patch",
                SETTINGS_URL,
                {"mqtt_hosts": "broker1, broker2:1884", "realtime_history_size": 50, "config_db_timeout": 1.5},
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        fields = self.fields(body)
        self.assertEqual(fields["mqtt_hosts"]["value"], "broker1,broker2:1884")
        self.assertEqual(fields["mqtt_hosts"]["source"], "ui")
        self.assertEqual(fields["realtime_history_size"]["value"], 50)
        self.assertEqual(body["updated_by"], "admin")
        self.assertIsNotNone(body["updated_at"])
        self.assertEqual(
            logs.output,
            ["INFO:service.views:service: admin changed mqtt_hosts, realtime_history_size, config_db_timeout"],
        )
        self.apply_settings.assert_awaited_once_with(["mqtt_hosts", "realtime_history_size", "config_db_timeout"])
        stored = ServiceSettings.objects.get()
        self.assertEqual((stored.mqtt_hosts, stored.realtime_history_size), ("broker1,broker2:1884", 50))
        self.assertEqual(stored.updated_by, self.admin)

        # Unchanged values are neither saved nor applied
        self.apply_settings.reset_mock()
        with self.assertNoLogs("service", level="INFO"):
            response = self.send("patch", SETTINGS_URL, {"realtime_history_size": 50})
        self.assertEqual(response.status_code, 200)
        self.apply_settings.assert_not_called()

        # null clears a value: the default is used again
        response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": None})
        self.assertEqual(self.fields(response.json())["mqtt_hosts"]["source"], "default")
        self.assertEqual(self.fields(response.json())["mqtt_hosts"]["value"], "default-broker")

    def test_secrets_are_write_only(self):
        """A string sets a secret, null clears it, omitting keeps it; the value is never returned or logged."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", SETTINGS_URL, {"mqtt_password": "top-secret", "config_db_password": "pw2"})
        self.assertNotContains(response, "top-secret")
        self.assertNotContains(response, "pw2")
        self.assertNotIn("top-secret", "\n".join(logs.output))
        self.assertIn("mqtt_password", logs.output[0])
        fields = self.fields(response.json())
        self.assertEqual((fields["mqtt_password"]["value"], fields["mqtt_password"]["is_set"]), (None, True))

        response = self.send("patch", SETTINGS_URL, {"mqtt_username": "user"})
        self.assertTrue(self.fields(response.json())["mqtt_password"]["is_set"])
        self.assertEqual(ServiceSettings.objects.get().mqtt_password, "top-secret")
        self.assertNotContains(self.client.get(SETTINGS_URL), "top-secret")

        response = self.send("patch", SETTINGS_URL, {"mqtt_password": None})
        fields = self.fields(response.json())
        self.assertEqual((fields["mqtt_password"]["is_set"], fields["mqtt_password"]["source"]), (False, "default"))
        self.assertIsNone(ServiceSettings.objects.get().mqtt_password)

    def assert_hidden(self, response):
        """The password s@cret is not in the response, neither encoded nor decoded."""
        self.assertNotContains(response, "s%40cret", status_code=response.status_code)
        self.assertNotContains(response, "s@cret", status_code=response.status_code)

    def test_host_option_secrets_round_trip(self):
        """A secret in the options of the MongoDB host is never returned or logged; the masked host keeps it."""
        options = "authMechanism=MONGODB-AWS&authMechanismProperties=AWS_SESSION_TOKEN:"
        host = f"mongodb://key:s%40cret@db/x?{options}t0ken%2Fx"
        masked = f"mongodb://key:********@db/x?{options}********"
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", SETTINGS_URL, {"config_db_host": host})
        self.assertEqual(response.status_code, 200)
        for page in (response, self.client.get(SETTINGS_URL)):
            self.assert_hidden(page)
            self.assertNotContains(page, "t0ken")
        self.assertNotIn("t0ken", "\n".join(logs.output))
        self.assertEqual(self.fields(response.json())["config_db_host"]["value"], masked)

        self.apply_settings.reset_mock()
        self.assertEqual(self.send("patch", SETTINGS_URL, {"config_db_host": masked}).status_code, 200)
        self.apply_settings.assert_not_called()
        self.assertEqual(ServiceSettings.objects.get().config_db_host, host)

        response = self.send("patch", SETTINGS_URL, {"config_db_host": masked.replace("@db", "@db2")})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(ServiceSettings.objects.get().config_db_host, host)

    def test_host_credentials_round_trip(self):
        """The password in the host is never returned; saving the masked host keeps it, a new one replaces it."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", SETTINGS_URL, {"config_db_host": "mongodb://kraken:s%40cret@db/x"})
        self.assertEqual(response.status_code, 200)
        self.assert_hidden(response)
        self.assertNotIn("s%40cret", "\n".join(logs.output))
        fields = self.fields(response.json())
        self.assertEqual(fields["config_db_host"]["value"], "mongodb://kraken:********@db/x")
        self.assertEqual(fields["config_db_username"]["overridden_by"], "config_db_host")
        self.assert_hidden(self.client.get(SETTINGS_URL))

        # Sent back unchanged: the password is kept
        self.apply_settings.reset_mock()
        response = self.send("patch", SETTINGS_URL, {"config_db_host": "mongodb://kraken:********@db/x"})
        self.assertEqual(response.status_code, 200)
        self.apply_settings.assert_not_called()

        # Another server or user needs the password, so that the stored one is never sent elsewhere. Username and
        # password cannot be set while the host has credentials.
        response = self.send("patch", SETTINGS_URL, {"config_db_host": "mongodb://kraken:********@db2/x"})
        self.assertEqual(response.status_code, 422)
        self.assert_hidden(response)
        self.assertEqual(ServiceSettings.objects.get().config_db_host, "mongodb://kraken:s%40cret@db/x")
        response = self.send(
            "patch",
            SETTINGS_URL,
            {"config_db_host": "mongodb://admin:********@db/x", "config_db_username": "user"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json()["details"]), {"config_db_host"})
        response = self.send("patch", SETTINGS_URL, {"config_db_username": "user"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Taken from the host URL", response.json()["details"]["config_db_username"][0])

        # A new password replaces the stored one
        response = self.send("patch", SETTINGS_URL, {"config_db_host": "mongodb://admin:n3w@db2/x"})
        self.assertNotContains(response, "n3w")
        self.assertEqual(ServiceSettings.objects.get().config_db_host, "mongodb://admin:n3w@db2/x")

        # Without credentials, the separate fields can be used again
        response = self.send("patch", SETTINGS_URL, {"config_db_host": "mongodb://db2/x", "config_db_username": "u"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.fields(response.json())["config_db_username"]["overridden_by"])

    def test_data_host_round_trip(self):
        """The password in the URL of the sensor data database is never returned, like that of the MongoDB host."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", SETTINGS_URL, {"data_db_host": "postgres://kraken:s@cret@pg/x"})
        self.assertEqual(response.status_code, 200)
        self.assert_hidden(response)
        self.assertNotIn("s%40cret", "\n".join(logs.output))
        self.assertEqual(ServiceSettings.objects.get().data_db_host, "postgres://kraken:s%40cret@pg/x")
        fields = self.fields(response.json())
        self.assertEqual(fields["data_db_host"]["value"], "postgres://kraken:********@pg/x")
        self.assertEqual(fields["data_db_name"]["overridden_by"], "data_db_host")
        self.assert_hidden(self.client.get(SETTINGS_URL))

        response = self.send("patch", SETTINGS_URL, {"data_db_host": "postgres://kraken:********@pg/x"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ServiceSettings.objects.get().data_db_host, "postgres://kraken:s%40cret@pg/x")
        response = self.send("patch", SETTINGS_URL, {"data_db_host": "postgres://kraken:********@pg2/x"})
        self.assertEqual(response.status_code, 422)
        self.assert_hidden(response)
        response = self.send("patch", SETTINGS_URL, {"data_db_name": "other"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Taken from the host URL", response.json()["details"]["data_db_name"][0])

    def test_locked(self):
        """Fields set in the environment cannot be changed."""
        with mock.patch.dict(os.environ, {"MQTT_HOST": "env-broker"}):
            fields = self.fields(self.client.get(SETTINGS_URL).json())
            self.assertEqual(fields["mqtt_hosts"]["value"], "env-broker")
            self.assertTrue(fields["mqtt_hosts"]["locked"])
            self.assertEqual(fields["mqtt_hosts"]["source"], "environment")
            response = self.send("patch", SETTINGS_URL, {"mqtt_hosts": "other", "mqtt_username": "user"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["details"], {"locked": ["mqtt_hosts"]})
        self.assertIn("mqtt_hosts", response.json()["error"])
        self.assertFalse(ServiceSettings.objects.exists())
        self.apply_settings.assert_not_called()

    def test_invalid(self):
        """Invalid values are rejected with the errors per field; nothing is stored."""
        response = self.send(
            "patch",
            SETTINGS_URL,
            {"mqtt_hosts": "bad host", "mqtt_topics": "a/#/b", "unknown": 1, "mqtt_username": "u"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json()["details"]), {"mqtt_hosts", "mqtt_topics", "unknown"})
        self.assertFalse(ServiceSettings.objects.exists())
        for body in ("[]", "{broken"):
            self.assertEqual(self.send("patch", SETTINGS_URL, body).status_code, 400)


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE, KRAKEN_MQTT=DEFAULT_MQTT)
class ApplyTests(ApiTestCase):
    """A saved change is applied without a restart."""

    def test_apply_on_save(self):
        """Only what a changed field is used by is restarted or applied, see service.apply."""
        self.client.force_login(self.admin)
        cases = (
            # The history size is applied in place, without reconnecting anything
            ({"realtime_history_size": 50}, {"apply_history_size"}),
            # The MQTT connection restarts the listener only
            ({"mqtt_hosts": "new-broker"}, {"restart_listener"}),
            ({"mqtt_topics": "lab/#"}, {"restart_listener"}),
            # The configuration database reconnects the repository and restarts the watcher only
            ({"config_db_timeout": 1.5}, {"reconnect_repository", "restart_watcher"}),
            # Several at once
            (
                {"config_db_name": "other", "mqtt_username": "u", "realtime_history_size": 60},
                {"reconnect_repository", "restart_watcher", "apply_history_size", "restart_listener"},
            ),
        )
        for values, expected in cases:
            with self.subTest(values=values), self.patch_apply() as calls:
                response = self.send("patch", SETTINGS_URL, values)
                self.assertEqual(response.status_code, 200)
                self.assertEqual({name for name, mock_object in calls.items() if mock_object.called}, expected)
                for name in expected:
                    calls[name].assert_called_once_with()

    def patch_apply(self):
        """Mock the restarts of service.apply; the context manager returns the mocks by name."""
        stack = contextlib.ExitStack()
        names = ("reconnect_repository", "restart_watcher", "apply_history_size", "restart_listener")
        calls = {name: stack.enter_context(mock.patch(f"service.apply.{name}")) for name in names}
        stack.enter_context(mock.patch("service.apply.datapool.reset_pool"))
        stack.enter_context(mock.patch("service.apply.datapool.restart_monitor"))

        @contextlib.contextmanager
        def context():
            with stack:
                yield calls

        return context()

    async def test_apply_everything(self):
        """Without the changed fields, everything is applied."""
        from service.apply import apply_settings  # pylint: disable=import-outside-toplevel

        with self.patch_apply() as calls:
            await apply_settings()
        for mock_object in calls.values():
            mock_object.assert_called_once_with()

    def test_apply_data_db(self):
        """A change of the sensor data database closes the pool and restarts the monitor, nothing else."""
        self.client.force_login(self.admin)
        with (
            override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE),
            mock.patch("service.apply.datapool.reset_pool") as reset_pool,
            mock.patch("service.apply.datapool.restart_monitor") as restart_monitor,
            mock.patch("service.apply.restart_listener") as restart_listener,
        ):
            response = self.send("patch", SETTINGS_URL, {"data_db_host": "pg"})
        self.assertEqual(response.status_code, 200)
        reset_pool.assert_called_once_with()
        restart_monitor.assert_awaited_once_with()
        restart_listener.assert_not_awaited()

    def test_apply_log_level(self):
        """A new log level is set on the root logger and the configured loggers, without touching the connections."""
        self.client.force_login(self.admin)
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        configured = logging.getLogger("kraken.test")
        self.addCleanup(configured.setLevel, configured.level)
        logging_settings = {"version": 1, "loggers": {"kraken.test": {}}}
        with (
            override_settings(KRAKEN_WEB=DEFAULT_WEB, LOGGING=logging_settings),
            mock.patch("service.apply.reconnect_repository") as reset_repository,
            mock.patch("service.apply.restart_watcher") as restart_watcher,
            mock.patch("service.apply.restart_listener") as restart_listener,
        ):
            response = self.send("patch", SETTINGS_URL, {"log_level": "debug", "session_days": 30})
            self.assertEqual(response.status_code, 200)
            self.assertEqual((root.level, configured.level), (logging.DEBUG, logging.DEBUG))
            reset_repository.assert_not_called()
            restart_watcher.assert_not_called()
            restart_listener.assert_not_called()

            # Cleared, the default applies again
            self.send("patch", SETTINGS_URL, {"log_level": None})
            self.assertEqual((root.level, configured.level), (logging.INFO, logging.INFO))

    def test_apply_at_startup(self):
        """The stored log level is applied when the server starts; the environment still wins."""
        from service.apply import apply_startup_settings  # pylint: disable=import-outside-toplevel

        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        ServiceSettings.objects.create(log_level="ERROR")
        with override_settings(KRAKEN_WEB=DEFAULT_WEB):
            apply_startup_settings()
            self.assertEqual(root.level, logging.ERROR)
            with mock.patch.dict(os.environ, {"LOG_LEVEL": "warning"}):
                apply_startup_settings()
            self.assertEqual(root.level, logging.WARNING)

    def test_warning_at_startup(self):
        """Credentials in the host that replace a username are reported once at startup."""
        from service.apply import apply_startup_settings  # pylint: disable=import-outside-toplevel

        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        environ = {"CONFIG_DATABASE_HOST": "mongodb://kraken:s%40cret@db", "CONFIG_DATABASE_USER": "user"}
        with override_settings(KRAKEN_WEB=DEFAULT_WEB), mock.patch.dict(os.environ, environ):
            with self.assertLogs("service.effective", level="WARNING") as logs:
                apply_startup_settings()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("CONFIG_DATABASE_USER is ignored", logs.output[0])
        self.assertNotIn("cret", logs.output[0])

    async def test_apply_without_listener(self):
        """Applying is safe if no listener or watcher runs: none is started."""
        from service.apply import apply_settings  # pylint: disable=import-outside-toplevel

        with mock.patch("service.apply.reconnect_repository") as reset_repository:
            await apply_settings()
        reset_repository.assert_called_once_with()
        from realtime.mqtt import get_listener_status  # pylint: disable=import-outside-toplevel

        self.assertEqual(get_listener_status()["state"], "stopped")
        from configdb import watcher  # pylint: disable=import-outside-toplevel

        self.assertIsNone(watcher._service.current)  # pylint: disable=protected-access


@override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE, KRAKEN_MQTT=DEFAULT_MQTT)
class ConnectionTestTests(ApiTestCase):
    """The connection test endpoint."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def test_config_db(self):
        """The stored settings, replaced by the unsaved overrides, are tested."""
        ServiceSettings.objects.create(config_db_username="stored-user", config_db_name="stored")
        FakeMongoClient.instances.clear()
        with mock.patch("service.connection.pymongo.MongoClient", FakeMongoClient):
            response = self.send(
                "post",
                TEST_URL,
                {"target": "config_db", "overrides": {"config_db_host": "mongodb://new:27017", "config_db_timeout": 1}},
            )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertIsInstance(body["latency_ms"], float)
        client = FakeMongoClient.instances[0]
        self.assertEqual(client.host, "mongodb://new:27017")
        self.assertEqual(client.options["username"], "stored-user")
        self.assertEqual(client.options["serverSelectionTimeoutMS"], 1000)
        self.assertFalse(ServiceSettings.objects.filter(config_db_host__isnull=False).exists())  # Nothing saved

    def test_config_db_host_credentials(self):
        """
        The unchanged masked host is tested with the stored password and without the separate credentials. The masked
        host with another server is refused, so that the stored password is not sent there.
        """
        ServiceSettings.objects.create(config_db_host="mongodb://kraken:s%40cret@db", config_db_password="pw")
        FakeMongoClient.instances.clear()
        with mock.patch("service.connection.pymongo.MongoClient", FakeMongoClient):
            response = self.send(
                "post",
                TEST_URL,
                {"target": "config_db", "overrides": {"config_db_host": "mongodb://kraken:********@db"}},
            )
        self.assertTrue(response.json()["ok"])
        client = FakeMongoClient.instances[0]
        self.assertEqual(client.host, "mongodb://kraken:s%40cret@db")
        self.assertNotIn("username", client.options)
        self.assertNotIn("password", client.options)
        response = self.send(
            "post", TEST_URL, {"target": "config_db", "overrides": {"config_db_host": "mongodb://other:********@new"}}
        )
        self.assertEqual(response.status_code, 422)
        response = self.send(
            "post", TEST_URL, {"target": "config_db", "overrides": {"config_db_host": "mongodb://kraken:********@new"}}
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(len(FakeMongoClient.instances), 1)  # The other server was never contacted
        self.assertIn("config_db_host", response.json()["details"])

    def test_data_db(self):
        """The sensor data database is tested with the unsaved overrides."""
        server = FakeServer()
        with mock.patch("service.postgres.psycopg.connect", server.connect):
            response = self.send("post", TEST_URL, {"target": "data_db", "overrides": {"data_db_host": "pg:6000"}})
        self.assertEqual(response.json()["message"], "Connected to PostgreSQL 16.4.")
        self.assertEqual((server.connections[0].options["host"], server.connections[0].options["port"]), ("pg", 6000))

    def test_data_db_reports_data_read(self):
        """A test with the saved settings tells the monitor whether sensor_data can be read, in both directions."""
        ServiceSettings.objects.create(data_db_host="pg")
        server = FakeServer(reads_data=False)
        with (
            mock.patch("service.postgres.psycopg.connect", server.connect),
            mock.patch("service.datapool.report_data_read") as report,
        ):
            # The saved timeout does not change where the test connects
            self.send("post", TEST_URL, {"target": "data_db", "overrides": {"data_db_timeout": 3}})
            server.reads_data = True
            self.send("post", TEST_URL, {"target": "data_db"})
            self.assertEqual(report.call_args_list, [mock.call(False), mock.call(True)])
            # Another server, another user or a failed test tell nothing about the connection of the web interface
            report.reset_mock()
            self.send("post", TEST_URL, {"target": "data_db", "overrides": {"data_db_host": "other"}})
            self.send("post", TEST_URL, {"target": "data_db", "overrides": {"data_db_username": "bob"}})
            server.down = True
            self.send("post", TEST_URL, {"target": "data_db"})
            report.assert_not_called()

    def test_data_db_url(self):
        """The unchanged masked URL is tested with the stored password; its parts replace the separate settings."""
        ServiceSettings.objects.create(data_db_host="postgres://kraken:s%40cret@pg/x", data_db_password="pw")
        server = FakeServer()
        with mock.patch("service.postgres.psycopg.connect", server.connect):
            response = self.send(
                "post",
                TEST_URL,
                {"target": "data_db", "overrides": {"data_db_host": "postgres://kraken:********@pg/x"}},
            )
        self.assertTrue(response.json()["ok"])
        options = server.connections[0].options
        self.assertEqual((options["user"], options["password"], options["dbname"]), ("kraken", "s@cret", "x"))

    def test_data_db_failure_hides_password(self):
        """The password of the URL is not returned if an error echoes it."""
        ServiceSettings.objects.create(data_db_host="postgres://kraken:s%40cret@pg/x")

        def factory(**options):
            raise ValueError(f"bad postgres://{options['user']}:s%40cret@{options['host']}")

        with mock.patch("service.postgres.psycopg.connect", factory):
            response = self.send("post", TEST_URL, {"target": "data_db"})
        self.assertIn("postgres://kraken:********@pg", response.json()["message"])
        self.assertNotContains(response, "s%40cret")

    def test_config_db_failure_hides_password(self):
        """The password is not returned if pymongo echoes it."""
        ServiceSettings.objects.create(config_db_host="mongodb://kraken:s%40cret@db")

        def factory(host, **options):
            raise ValueError(f"bad {host}")

        with mock.patch("service.connection.pymongo.MongoClient", factory):
            response = self.send("post", TEST_URL, {"target": "config_db"})
        self.assertEqual(response.json()["ok"], False)
        self.assertIn("mongodb://kraken:********@db", response.json()["message"])
        self.assertNotContains(response, "cret")

    def test_config_db_failure(self):
        """A failed connection is reported, not raised."""
        with mock.patch("service.connection.pymongo.MongoClient", FakeMongoClient.failing):
            response = self.send("post", TEST_URL, {"target": "config_db"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ok"], False)
        self.assertIn("No servers found", response.json()["message"])

    def test_mqtt(self):
        """The MQTT brokers are tested with the overrides."""
        FakeMqttClient.instances.clear()
        with mock.patch("service.connection.aiomqtt.Client", FakeMqttClient):
            response = self.send(
                "post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": "b1:1884", "mqtt_password": "pw"}}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["message"], "Connected to MQTT broker b1:1884.")
        self.assertEqual(FakeMqttClient.instances[0].kwargs["password"], "pw")
        self.assertNotContains(response, 'pw"')

    def test_email(self):
        """The SMTP server is tested with the overrides."""
        with mock.patch(
            "service.views.check_email", return_value={"ok": True, "message": "Connected.", "latency_ms": 1.0}
        ) as check:
            response = self.send(
                "post",
                TEST_URL,
                {"target": "email", "overrides": {"email_host": "smtp+ssl://mailer:p%40w@smtp.new.example:2525"}},
            )
        self.assertEqual(response.json(), {"ok": True, "message": "Connected.", "latency_ms": 1.0})
        config = check.call_args.args[0]
        self.assertEqual((config["host"], config["port"], config["security"]), ("smtp.new.example", 2525, "SSL"))
        self.assertEqual((config["username"], config["password"]), ("mailer", "p@w"))

    def test_email_failure(self):
        """A failed test of the SMTP server is logged as an error."""
        message = "Cannot connect to the SMTP server smtp.new.example:587: the hostname smtp.new.example is unknown."
        failure = {"ok": False, "message": message, "latency_ms": None, "warning": False}
        with (
            mock.patch("service.views.check_email", return_value=failure),
            self.assertLogs("service.views", "ERROR") as logs,
        ):
            response = self.send(
                "post", TEST_URL, {"target": "email", "overrides": {"email_host": "smtp+tls://smtp.new.example"}}
            )
        self.assertEqual(response.json(), failure)
        self.assertEqual(logs.output, ["ERROR:service.views:service: SMTP connection test failed: " + message])

    def test_invalid(self):
        """Invalid requests are rejected."""
        for body, status in (
            ({"target": "nope"}, 422),
            ({"target": "web"}, 422),
            ({"target": "mqtt", "overrides": []}, 422),
            ({"target": "mqtt", "extra": 1}, 422),
            ({"target": "mqtt", "overrides": {"mqtt_hosts": "bad host"}}, 422),
            ("[1]", 400),
        ):
            response = self.send("post", TEST_URL, body)
            self.assertEqual(response.status_code, status, body)
        with mock.patch.dict(os.environ, {"MQTT_HOST": "env"}):
            response = self.send("post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": "other"}})
        self.assertEqual(response.status_code, 409)


@override_settings(KRAKEN_MQTT=DEFAULT_MQTT, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ConnectionTestLimitTests(ApiTestCase):
    """An admin can start only so many connection tests and test emails per minute, so that they scan no network."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.admin.email = "admin@example.com"
        self.admin.save()
        patcher = mock.patch("service.views.check_mqtt", mock.AsyncMock(return_value={"ok": True}))
        self.check_mqtt = patcher.start()
        self.addCleanup(patcher.stop)

    def test(self, host="broker"):
        """Start a connection test of the MQTT broker `host`."""
        return self.send("post", TEST_URL, {"target": "mqtt", "overrides": {"mqtt_hosts": host}})

    def test_limit(self):
        """The tests over the limit are refused without a connection, test emails too; other admins are not."""
        limit = ratelimit.CONNECTION_TESTS_PER_USER.limit
        for port in range(limit - 1):
            self.assertEqual(self.test(f"192.0.2.1:{port + 1}").status_code, 200)
        overrides = {"email_host": "smtp+tls://smtp.example.com", "email_from": "kraken@example.com"}
        self.assertTrue(self.send("post", TEST_EMAIL_URL, {"overrides": overrides}).json()["ok"])
        mail.outbox.clear()
        with self.assertLogs("service.views", "WARNING") as logs:
            response = self.test()
            email = self.send("post", TEST_EMAIL_URL, {"overrides": overrides})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"], "Too many connection tests. Try again in a minute.")
        self.assertEqual(email.status_code, 429)
        self.assertEqual(logs.output, ["WARNING:service.views:service: admin started too many connection tests"] * 2)
        self.assertEqual(self.check_mqtt.await_count, limit - 1)
        self.assertEqual(mail.outbox, [])

        carol = get_user_model().objects.create_user("carol", password=PASSWORD, is_superuser=True)
        self.client.force_login(carol)
        self.assertEqual(self.test().status_code, 200)

    def test_invalid_tests_are_not_counted(self):
        """A test that is refused before it connects does not count."""
        for _ in range(ratelimit.CONNECTION_TESTS_PER_USER.limit + 1):
            self.assertEqual(self.send("post", TEST_URL, {"target": "nope"}).status_code, 422)
            self.assertEqual(self.send("post", TEST_EMAIL_URL, {"overrides": []}).status_code, 422)
        self.assertEqual(self.test().status_code, 200)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class TestEmailTests(ApiTestCase):
    """The test email of the settings page goes to the admin's own address."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.admin.email = "admin@example.com"
        self.admin.save()
        mail.outbox.clear()

    def test_send(self):
        """The unsaved overrides are used; nothing is stored."""
        overrides = {"email_host": "smtp+tls://smtp.example.com", "email_from": "Kraken <kraken@example.com>"}
        with self.assertLogs("service.views", "INFO") as logs:
            response = self.send("post", TEST_EMAIL_URL, {"overrides": overrides})
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["message"], "Sent a test email to admin@example.com.")
        self.assertIsInstance(body["latency_ms"], float)
        self.assertEqual(logs.output, ["INFO:service.views:service: admin sent a test email"])
        (sent,) = mail.outbox
        self.assertEqual(
            (sent.to, sent.from_email, sent.subject),
            (["admin@example.com"], "Kraken <kraken@example.com>", "Kraken test email"),
        )
        self.assertIn("Hello admin,", sent.body)
        self.assertFalse(ServiceSettings.objects.filter(email_host__isnull=False).exists())

    def test_not_configured(self):
        """Without a host or a sender, nothing can be sent."""
        response = self.send("post", TEST_EMAIL_URL, {"overrides": {"email_host": "smtp+tls://smtp.example.com"}})
        self.assertEqual(
            response.json(),
            {"ok": False, "message": "Set the SMTP server and the sender first.", "latency_ms": None, "warning": False},
        )
        self.assertEqual(mail.outbox, [])

    def test_failure(self):
        """A failure of the SMTP server is reported."""
        overrides = {"email_host": "smtp+tls://smtp.example.com", "email_from": "kraken@example.com"}
        error = ConnectionRefusedError(111, "Connection refused")
        with (
            mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=error),
            self.assertLogs("service.views", "ERROR") as logs,
        ):
            response = self.send("post", TEST_EMAIL_URL, {"overrides": overrides})
        reason = "the server refused the connection (check the port)."
        self.assertEqual(
            response.json()["message"], "Cannot send the email through the SMTP server smtp.example.com:587: " + reason
        )
        self.assertEqual(
            logs.output,
            [f"ERROR:service.views:service: admin cannot send a test email through smtp.example.com:587: {reason}"],
        )
        self.assertFalse(response.json()["ok"])

    def test_without_address(self):
        """An admin without an email address is told to add one."""
        self.admin.email = ""
        self.admin.save()
        response = self.send("post", TEST_EMAIL_URL, {})
        self.assertEqual(response.json()["message"], "Your account has no email address. Add one on your profile page.")

    def test_invalid(self):
        """Invalid requests are rejected."""
        for body, status in (
            ({"overrides": []}, 422),
            ({"target": "email"}, 422),
            ({"overrides": {"email_from": "not an address"}}, 422),
            ("[1]", 400),
        ):
            self.assertEqual(self.send("post", TEST_EMAIL_URL, body).status_code, status, body)
