"""Tests of the last change of the service settings: the user is cached by its id and shown with its current name."""

import threading
from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import SimpleTestCase, TestCase

from service import effective
from service.models import ServiceSettings
from service.tests.helpers import isolate_settings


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
        self.assertEqual(effective.last_change()["updated_by"], "bob")
        user.username = "robert"
        user.save()
        self.assertEqual(effective.last_change()["updated_by"], "robert")
        user.delete()
        self.assertEqual(effective.last_change(), {"updated_at": "2026-12-07T09:30:00+00:00", "updated_by": None})

    def test_last_change_without_user_table(self):
        """If the name cannot be read, the change is shown without it."""
        saved_by("bob")
        with mock.patch.object(effective, "_username_of", side_effect=OperationalError("no such table")):
            with self.assertLogs("service.effective", level="DEBUG") as logs:
                self.assertIsNone(effective.last_change()["updated_by"])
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

        stored: tuple[dict, dict] = ({}, {"updated_at": None, "updated_by": 7})
        with (
            mock.patch.object(effective, "_stored", return_value=stored),
            mock.patch.object(effective, "_username_of", side_effect=username_of),
        ):
            self.assertEqual(effective.last_change(), {"updated_at": None, "updated_by": "user 7"})
        self.assertIsNot(threads[0], threading.current_thread())

    async def test_name_cannot_be_read(self):
        """If the name cannot be read in the helper thread, the change is shown without it."""
        stored: tuple[dict, dict] = ({}, {"updated_at": None, "updated_by": 7})
        with (
            mock.patch.object(effective, "_stored", return_value=stored),
            mock.patch.object(effective, "_username_of", side_effect=OperationalError("no such table")),
        ):
            self.assertIsNone(effective.last_change()["updated_by"])
