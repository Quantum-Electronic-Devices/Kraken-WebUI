"""Tests of the user model: Django's user, keyed by a UUID."""

import io
import uuid
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from service.models import User
from service.roles import role_of


class UserModelTests(TestCase):
    """The users are keyed by a random UUID; everything else is Django's user."""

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
