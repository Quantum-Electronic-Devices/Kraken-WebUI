"""Tests of the stored service settings: the cache of the values and of the last change, read off the event loop."""

import threading
from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase, override_settings

from service import effective, stored
from service.models import ServiceSettings
from service.tests.helpers import DEFAULT_MQTT, isolate_settings


def saved_by(username):
    """Save the settings as changed by a new user ``username`` at a fixed time. Returns the user."""
    user = get_user_model().objects.create_user(username)
    ServiceSettings.objects.update_or_create(pk=1, defaults={"updated_at": WHEN, "updated_by": user})
    return user


# The time of the saved change
WHEN = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)


class LastChangeTests(TestCase):
    """The name of the user who last changed the settings is read when it is shown."""

    def setUp(self):
        isolate_settings(self)

    def test_last_change_follows_renames(self):
        """A user renamed or deleted after the settings were cached is shown with the new name, or not at all."""
        user = saved_by("bob")
        self.assertEqual(stored.last_change()["updated_by"], "bob")
        user.username = "robert"
        user.save()
        self.assertEqual(stored.last_change()["updated_by"], "robert")
        user.delete()
        self.assertEqual(stored.last_change(), {"updated_at": "2026-12-07T09:30:00+00:00", "updated_by": None})

    def test_last_change_without_user_table(self):
        """If the name cannot be read, the change is shown without it."""
        saved_by("bob")
        with mock.patch.object(stored, "_username_of", side_effect=OperationalError("no such table")):
            with self.assertLogs("service.stored", level="DEBUG") as logs:
                self.assertIsNone(stored.last_change()["updated_by"])
        self.assertIn("no such table", logs.output[0])


class LastChangeEventLoopTests(SimpleTestCase):
    """On the event loop, the name is read in a helper thread."""

    databases = {"default"}

    def setUp(self):
        isolate_settings(self)

    async def test_name_read_in_thread(self):
        """The name of the user who last changed the settings is read in a helper thread on the event loop."""
        threads = []

        def username_of(user_id):
            threads.append(threading.current_thread())
            return f"user {user_id}"

        cached: tuple[dict, dict] = ({}, {"updated_at": None, "updated_by": 7})
        with (
            mock.patch.object(stored, "_stored", return_value=cached),
            mock.patch.object(stored, "_username_of", side_effect=username_of),
        ):
            self.assertEqual(stored.last_change(), {"updated_at": None, "updated_by": "user 7"})
        self.assertIsNot(threads[0], threading.current_thread())

    async def test_name_cannot_be_read(self):
        """If the name cannot be read in the helper thread, the change is shown without it."""
        cached: tuple[dict, dict] = ({}, {"updated_at": None, "updated_by": 7})
        with (
            mock.patch.object(stored, "_stored", return_value=cached),
            mock.patch.object(stored, "_username_of", side_effect=OperationalError("no such table")),
        ):
            self.assertIsNone(stored.last_change()["updated_by"])


class CacheTests(TestCase):
    """The values of the settings page are cached and the cache follows the saved row."""

    def setUp(self):
        isolate_settings(self)

    def test_cached(self):
        """The row is read once; saving and deleting update the cache without another query."""
        with self.assertNumQueries(1):
            self.assertEqual(stored.ui_values(), {})
            self.assertEqual(stored.ui_values(), {})
        instance = ServiceSettings.load()
        instance.mqtt_hosts = "broker"
        instance.save()
        with self.assertNumQueries(0):
            self.assertEqual(stored.ui_values(), {"mqtt_hosts": "broker"})
        instance.delete()
        with self.assertNumQueries(1):
            self.assertEqual(stored.ui_values(), {})

    def test_last_change(self):
        """When the settings were last changed is cached with the values; the user by its id, see below."""
        self.assertEqual(stored.last_change(), {"updated_at": None, "updated_by": None})
        user = get_user_model().objects.create_user("bob")
        instance = ServiceSettings.load()
        instance.updated_at = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
        instance.updated_by = user
        instance.save()
        stored.invalidate()
        self.assertEqual(stored.last_change(), {"updated_at": "2026-12-07T09:30:00+00:00", "updated_by": "bob"})
        instance.mqtt_hosts = "broker"
        instance.save()
        # Only the name is read: the row is not
        with self.assertNumQueries(1):
            self.assertEqual(stored.last_change()["updated_by"], "bob")
        with mock.patch.object(stored, "_load", return_value=None):
            stored.invalidate()
            self.assertEqual(stored.last_change(), {"updated_at": None, "updated_by": None})

    def test_read_from_database(self):
        """An empty cache is filled from the stored row."""
        ServiceSettings.objects.create(mqtt_topics="a/#", realtime_history_size=7)
        stored.invalidate()
        self.assertEqual(stored.ui_values(), {"mqtt_topics": "a/#", "realtime_history_size": 7})

    def test_missing_table(self):
        """If the table does not exist (before migrate), the environment and defaults are used and nothing cached."""
        with mock.patch.object(
            ServiceSettings.objects, "filter", side_effect=OperationalError("no such table: service_servicesettings")
        ):
            with self.assertLogs("service.stored", level="DEBUG") as logs:
                self.assertEqual(stored.ui_values(), {})
            self.assertIn("no such table", logs.output[0])
            with override_settings(KRAKEN_MQTT=DEFAULT_MQTT):
                self.assertEqual(effective.value("mqtt_hosts"), "default-broker")
        self.assertIsNone(stored._cache)  # pylint: disable=protected-access

    def test_concurrent_save(self):
        """Values saved while the cache is being filled are not overwritten with older ones."""
        instance = ServiceSettings(mqtt_hosts="newer")

        def load():
            stored.store(instance)
            return {"mqtt_hosts": "older"}, stored.change_of(None)

        with mock.patch.object(stored, "_load", side_effect=load):
            self.assertEqual(stored.ui_values(), {"mqtt_hosts": "newer"})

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
            return {"mqtt_hosts": "broker"}, stored.change_of(None)

        with mock.patch.object(stored, "_query", side_effect=query):
            self.assertEqual(stored.ui_values(), {"mqtt_hosts": "broker"})
        self.assertIsNot(threads[0], threading.current_thread())

    async def test_query_in_thread(self):
        """A real query works from the event loop, too."""
        self.assertEqual(stored.ui_values(), {})
