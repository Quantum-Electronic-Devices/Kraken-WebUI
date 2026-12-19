"""Tests of the user model: Django's user, keyed by a UUID."""

import io
import uuid
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from service.models import User
from service.roles import role_of


class UserModelTests(TestCase):
    """The users are keyed by a random UUID; everything else is Django's user."""

    def test_model(self):
        """The project's user model is keyed by a UUID that cannot be edited."""
        self.assertEqual(settings.AUTH_USER_MODEL, "service.User")
        self.assertIs(get_user_model(), User)
        field = User._meta.pk  # pylint: disable=protected-access
        self.assertEqual((field.name, field.get_internal_type(), field.editable), ("id", "UUIDField", False))

    def test_random_ids(self):
        """Every user gets another random UUID; the username is only the name to sign in with."""
        alice = User.objects.create_user("alice", password="Kraken-test-pass-1")
        bob = User.objects.create_user("bob")
        self.assertIsInstance(alice.pk, uuid.UUID)
        self.assertEqual(alice.pk.version, 4)
        self.assertNotEqual(alice.pk, bob.pk)
        alice.username = "alicia"
        alice.save()
        alice.refresh_from_db()
        self.assertEqual(
            (User.objects.get(pk=alice.pk).username, alice.check_password("Kraken-test-pass-1")), ("alicia", True)
        )

    def test_django_behaviour(self):
        """The usernames are normalized and validated like Django's; the roles are the flags of Django's user."""
        self.assertEqual(User.normalize_username("ａｌｉｃｅ"), "alice")
        self.assertEqual(User.USERNAME_FIELD, "username")
        admin = User.objects.create_superuser("root", "root@example.com", "Kraken-test-pass-2")
        self.assertEqual((admin.is_staff, admin.is_superuser, role_of(admin)), (True, True, "admin"))
        self.assertEqual(role_of(User.objects.create_user("viewer")), "viewer")

    def test_createsuperuser(self):
        """``createsuperuser`` creates an admin."""
        with mock.patch.dict("os.environ", {"DJANGO_SUPERUSER_PASSWORD": "Kraken-test-pass-3"}):
            call_command(
                "createsuperuser",
                interactive=False,
                username="admin",
                email="admin@example.com",
                stdout=io.StringIO(),
            )
        admin = User.objects.get(username="admin")
        self.assertIsInstance(admin.pk, uuid.UUID)
        self.assertEqual(role_of(admin), "admin")
        self.assertTrue(admin.check_password("Kraken-test-pass-3"))
