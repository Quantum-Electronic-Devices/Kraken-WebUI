"""Tests of the system checks of the service app."""

from unittest import mock

from django.core import checks
from django.db import OperationalError
from django.test import TestCase

from service.checks import check_shared_emails
from service.models import User


class SharedEmailTests(TestCase):
    """Email addresses shared by several active users are reported."""

    @classmethod
    def setUpTestData(cls):
        users = User.objects
        users.create_user("carol", email="Lab@Example.com")
        users.create_user("alice", email="lab@example.com")
        users.create_user("bob", email="LAB@example.com", is_active=False)
        users.create_user("dave", email="dave@example.com")
        users.create_user("erin", email="")
        users.create_user("frank", email="")

    def test_shared_email(self):
        """One warning per address shared by active users, ignoring the case; empty addresses are not shared."""
        warnings = check_shared_emails(databases=["default"])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].id, "service.W001")
        self.assertEqual(warnings[0].level, checks.WARNING)
        self.assertEqual(warnings[0].obj, User)
        self.assertEqual(
            warnings[0].msg, "Several active users share the email address 'lab@example.com': 'alice', 'carol'."
        )

    def test_natural_order(self):
        """The addresses and the users are in natural order: numbers by value, case-insensitively, ties by the text."""
        users = User.objects
        for name in ("user10", "User2", "user2", "user1"):
            users.create_user(name, email="lab10@example.com")
        users.create_user("ann", email="Lab9@example.com")
        users.create_user("ben", email="lab9@example.com")
        self.assertEqual(
            [warning.msg for warning in check_shared_emails(databases=["default"])],
            [
                "Several active users share the email address 'lab9@example.com': 'ann', 'ben'.",
                "Several active users share the email address 'lab10@example.com': "
                "'user1', 'User2', 'user2', 'user10'.",
                "Several active users share the email address 'lab@example.com': 'alice', 'carol'.",
            ],
        )

    def test_unique_emails(self):
        """No warning without shared addresses."""
        User.objects.filter(username="carol").update(email="carol@example.com")
        self.assertEqual(check_shared_emails(databases=["default"]), [])

    def test_registered(self):
        """The check runs with the database checks only (migrate, check --database)."""
        self.assertNotIn("service.W001", [message.id for message in checks.run_checks()])
        self.assertIn("service.W001", [message.id for message in checks.run_checks(databases=["default"])])
        self.assertEqual(check_shared_emails(databases=["other"]), [])

    def test_not_migrated(self):
        """A database without the users table is not checked."""
        with mock.patch("django.db.models.query.QuerySet.__iter__", side_effect=OperationalError("no such table")):
            self.assertEqual(check_shared_emails(databases=["default"]), [])
