"""Tests of the snapshots of the streams."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from realtime import snapshots


class UsersSnapshotTests(TestCase):
    """The user accounts of the ``users`` stream."""

    def test_natural_order(self):
        """The users are in natural order: numbers by their value, case-insensitively, ties by the username."""
        for name in ("user10", "User2", "user2", "user1"):
            get_user_model().objects.create_user(name)
        self.assertEqual(
            [user["username"] for user in snapshots.users()["users"]], ["user1", "User2", "user2", "user10"]
        )
