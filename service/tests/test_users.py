"""Tests of the user management API and its guard rails."""

import sys
import threading
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter

from core import ratelimit
from service import verification, views
from service.models import AccountsChange, UserProfile
from service.tests.base import PASSWORD, ApiTestCase
from service.tests.helpers import isolate_settings
from service.users import PASSWORD_INCORRECT, PASSWORD_TRIES_EXCEEDED, guard_admin_change, last_change

User = get_user_model()
USERS_URL = reverse("service:users")


def user_url(user_or_id):
    """The URL of a user."""
    return reverse("service:user", args=[getattr(user_or_id, "pk", user_or_id)])


class UserApiTestCase(ApiTestCase):
    """Logged in as admin."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)


class ListTests(UserApiTestCase):
    """Listing the users."""

    def test_list(self):
        """All users with their role, sorted by username; never a password hash."""
        response = self.client.get(USERS_URL)
        self.assertEqual(response.status_code, 200)
        users = response.json()
        self.assertEqual([user["username"] for user in users], ["admin", "editor", "viewer"])
        self.assertEqual([user["role"] for user in users], ["admin", "editor", "viewer"])
        self.assertEqual(
            set(users[0]),
            {
                "id",
                "username",
                "first_name",
                "last_name",
                "email",
                "email_verified",
                "must_change_password",
                "role",
                "is_active",
                "last_login",
                "date_joined",
                "revision",
                "role_changed_at",
                "role_changed_by",
            },
        )
        self.assertNotContains(response, "pbkdf2")
        self.assertNotContains(response, '"password"')
        admin = next(user for user in users if user["username"] == "admin")
        self.assertIsNotNone(admin["last_login"])  # force_login sets it
        self.assertIsNone(next(user for user in users if user["username"] == "viewer")["last_login"])

    def test_natural_order(self):
        """The users are in natural order: numbers by their value, case-insensitively, ties by the username."""
        for name in ("user10", "User2", "user2", "user1"):
            User.objects.create_user(name)
        users = self.client.get(USERS_URL).json()
        self.assertEqual(
            [user["username"] for user in users], ["admin", "editor", "user1", "User2", "user2", "user10", "viewer"]
        )


class CreateTests(UserApiTestCase):
    """Creating users."""

    def test_create(self):
        """The user is created with the role and a hashed password; the change is logged."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send(
                "post",
                USERS_URL,
                {
                    "username": "carol",
                    "password": PASSWORD,
                    "role": "editor",
                    "first_name": "Carol",
                    "last_name": "C",
                    "email": "carol@example.com",
                },
            )
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual((body["username"], body["role"], body["is_active"]), ("carol", "editor", True))
        user = User.objects.get(username="carol")
        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotContains(response, PASSWORD, status_code=201)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("service: admin changed user 'carol': created", logs.output[0])
        self.assertNotIn(PASSWORD, logs.output[0])

    def test_password_hidden_in_error_reports(self):
        """The new password is hidden in the variables that an error report of the view would show."""
        seen: dict[str, object] = {}

        def report_variables(*_args):
            """Read the variables of the view as the error report would, while the view runs."""
            frame = sys._getframe(1)  # pylint: disable=protected-access
            while frame.f_code.co_name != "_create_user":
                parent = frame.f_back
                assert parent is not None
                frame = parent
            seen.update(SafeExceptionReporterFilter().get_traceback_frame_variables(None, frame))

        with mock.patch.object(views, "set_must_change_password", side_effect=report_variables):
            response = self.send("post", USERS_URL, {"username": "carol", "password": PASSWORD})
        self.assertEqual(response.status_code, 201)
        for name in ("data", "cleaned", "password"):
            self.assertNotIn(PASSWORD, repr(seen[name]))

    def test_defaults(self):
        """Without a role a viewer is created."""
        response = self.send(
            "post", USERS_URL, {"username": "dave", "password": PASSWORD, "is_active": False, "email": ""}
        )
        self.assertEqual(response.json()["role"], "viewer")
        self.assertFalse(response.json()["is_active"])

    def test_admin(self):
        """An admin is staff, too."""
        self.send("post", USERS_URL, {"username": "erin", "password": PASSWORD, "role": "admin"})
        user = User.objects.get(username="erin")
        self.assertTrue(user.is_staff and user.is_superuser)

    def test_invalid(self):
        """Invalid fields are rejected per field."""
        response = self.send(
            "post",
            USERS_URL,
            {
                "role": "owner",
                "email": "nope",
                "first_name": 1,
                "is_active": "yes",
                "unknown": 1,
                "last_name": "x" * 151,
            },
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            set(response.json()["details"]),
            {"username", "password", "role", "email", "first_name", "is_active", "unknown", "last_name"},
        )
        for username in ("", "bad name!", "x" * 151, None):
            response = self.send("post", USERS_URL, {"username": username, "password": PASSWORD})
            self.assertEqual(response.status_code, 422, username)
            self.assertEqual(list(response.json()["details"]), ["username"])
        for name in ("Frank\nDear customer", "Fr\tank", "Fr\x00ank", "Fr\u2028ank", "\u202eknarF", "Fr\u2066ank"):
            response = self.send("post", USERS_URL, {"username": "frank", "password": PASSWORD, "last_name": name})
            self.assertEqual(
                response.json()["details"],
                {"last_name": ["Names cannot contain line breaks or control characters."]},
                repr(name),
            )
        for email in ('"fr\x1b[2Jank"@example.com', '"fr\x08ank"@example.com', "frank@exa\u202emple.com"):
            response = self.send("post", USERS_URL, {"username": "frank", "password": PASSWORD, "email": email})
            self.assertEqual(
                response.json()["details"],
                {"email": ["Email addresses cannot contain control characters."]},
                repr(email),
            )
        for password in ("", None):
            response = self.send("post", USERS_URL, {"username": "frank", "password": password})
            self.assertEqual(list(response.json()["details"]), ["password"])
        for body in ("[]", "{broken"):
            self.assertEqual(self.send("post", USERS_URL, body).status_code, 400)
        self.assertEqual(
            self.send("post", USERS_URL, {"username": "x", "password": PASSWORD, "email": 1}).status_code, 422
        )

    def test_password_validators(self):
        """The password validators of Django are applied."""
        for password in ("123", "password", "12345678901", "grace-hopper1"):
            response = self.send("post", USERS_URL, {"username": "grace-hopper", "password": password})
            self.assertEqual(response.status_code, 422, password)
            self.assertIn("password", response.json()["details"])
        self.assertFalse(User.objects.filter(username="grace-hopper").exists())

    def test_duplicate(self):
        """A username can only be used once, also in another spelling (full-width letters); the case counts."""
        for username in ("editor", "\uff45ditor"):
            response = self.send("post", USERS_URL, {"username": username, "password": PASSWORD})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["error"], "A user named 'editor' already exists.")
        response = self.send("post", USERS_URL, {"username": "Editor", "password": PASSWORD})
        self.assertEqual(response.status_code, 201)

    def test_username_spelling(self):
        """A username is stored as the login form reads it (NFKC), so that it can be used to sign in."""
        response = self.send("post", USERS_URL, {"username": " \uff43arol ", "password": PASSWORD})
        self.assertEqual(response.json()["username"], "carol")
        self.assertTrue(Client().login(username="carol", password=PASSWORD))

    def test_duplicate_race(self):
        """A user created concurrently is detected by the unique index."""
        with mock.patch.object(User, "save", side_effect=IntegrityError("UNIQUE constraint failed")):
            response = self.send("post", USERS_URL, {"username": "heidi", "password": PASSWORD})
        self.assertEqual(response.status_code, 409)

    def test_duplicate_email(self):
        """An email address can only be used by one user, ignoring the case; an empty one by any number of users."""
        self.editor.email = "Editor@Example.com"
        self.editor.save()
        response = self.send(
            "post", USERS_URL, {"username": "ivan", "password": PASSWORD, "email": " editor@EXAMPLE.com "}
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"email": ["The email address is already used by 'editor'."]})
        self.assertFalse(User.objects.filter(username="ivan").exists())
        for username in ("judy", "mallory"):
            response = self.send("post", USERS_URL, {"username": username, "password": PASSWORD, "email": ""})
            self.assertEqual(response.status_code, 201)


class UpdateTests(UserApiTestCase):
    """Changing users."""

    def test_email_set_by_admin_is_confirmed(self):
        """An address an admin sets counts as confirmed, also for a user who had not confirmed theirs."""
        User.objects.filter(pk=self.viewer.pk).update(email="viewer@example.com")
        verification.set_verified(self.viewer, False)
        response = self.send("patch", user_url(self.viewer), {"first_name": "Vic"})
        self.assertFalse(response.json()["email_verified"])  # The address was not changed
        # The form of the users page sends the address with the name, also if only the name was changed
        response = self.send("patch", user_url(self.viewer), {"first_name": "Vic", "email": "viewer@example.com"})
        self.assertFalse(response.json()["email_verified"])
        self.assertFalse(UserProfile.objects.get(user=self.viewer).email_verified)
        response = self.send("patch", user_url(self.viewer), {"email": "vic@example.com"})
        self.assertTrue(response.json()["email_verified"])
        response = self.send("post", USERS_URL, {"username": "dora", "password": PASSWORD, "email": "dora@example.com"})
        self.assertTrue(response.json()["email_verified"])
        self.assertTrue(UserProfile.objects.get(user__username="dora").email_verified)

    def test_password_set_by_admin_must_be_changed(self):
        """
        A user whose password an admin set, when creating the user or later, must change it; an admin who changes their
        own password need not.
        """
        response = self.send("post", USERS_URL, {"username": "dora", "password": PASSWORD})
        self.assertTrue(response.json()["must_change_password"])
        self.assertTrue(UserProfile.objects.get(user__username="dora").must_change_password)
        response = self.send("patch", user_url(self.viewer), {"first_name": "Vic"})
        self.assertFalse(response.json()["must_change_password"])
        self.assertFalse(UserProfile.objects.filter(user=self.viewer).exists())
        response = self.send("patch", user_url(self.viewer), {"password": "123"})  # Invalid: nothing is saved
        self.assertEqual(response.status_code, 422)
        self.assertFalse(UserProfile.objects.filter(user=self.viewer).exists())
        response = self.send("patch", user_url(self.viewer), {"password": "Another-Secret-77"})
        self.assertTrue(response.json()["must_change_password"])
        self.assertTrue(UserProfile.objects.get(user=self.viewer).must_change_password)
        # Another admin set the password of an admin: admins are not exempt
        response = self.send("patch", user_url(self.editor), {"role": "admin", "password": "Another-Secret-77"})
        self.assertTrue(response.json()["must_change_password"])
        response = self.send("patch", user_url(self.admin), {"password": "Another-Secret-77"})
        self.assertFalse(response.json()["must_change_password"])
        self.assertFalse(UserProfile.objects.filter(user=self.admin, must_change_password=True).exists())

    def test_update(self):
        """Role, names, email and the active flag can be changed; the change is logged."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send(
                "patch",
                user_url(self.viewer),
                {"role": "admin", "first_name": " Vic ", "email": "vic@example.com", "is_active": True},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "admin")
        self.assertEqual(response.json()["first_name"], "Vic")
        self.viewer.refresh_from_db()
        self.assertTrue(self.viewer.is_superuser and self.viewer.is_staff)
        self.assertEqual(
            logs.output[0].split(":", 2)[2], "service: admin changed user 'viewer': email, first_name, role"
        )

        response = self.send("patch", user_url(self.viewer), {"role": "viewer", "is_active": False})
        self.assertEqual(response.status_code, 200)
        self.viewer.refresh_from_db()
        self.assertFalse(self.viewer.is_staff or self.viewer.is_superuser or self.viewer.is_active)

    def test_deactivation_ends_sessions(self):
        """The sessions of a deactivated user do not go on when the user is reactivated; those of other users stay."""
        browser, other = Client(), Client()
        browser.force_login(self.viewer)
        other.force_login(self.editor)
        url = reverse("configdb:schema")
        self.assertEqual(browser.get(url).status_code, 200)
        for active in (False, True):
            self.assertEqual(self.send("patch", user_url(self.viewer), {"is_active": active}).status_code, 200)
        self.assertEqual(browser.get(url).status_code, 401)
        self.assertEqual(other.get(url).status_code, 200)
        self.assertEqual(self.client.get(USERS_URL).status_code, 200)

    def test_empty_update(self):
        """An empty update changes and logs nothing."""
        with self.assertNoLogs("service", level="INFO"):
            response = self.send("patch", user_url(self.editor), {})
        self.assertEqual(response.json()["role"], "editor")

    def test_password(self):
        """A new password is validated and hashed; the change is logged without the password."""
        response = self.send("patch", user_url(self.editor), {"password": "123"})
        self.assertEqual(response.status_code, 422)
        self.editor.refresh_from_db()
        self.assertTrue(self.editor.check_password(PASSWORD))
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", user_url(self.editor), {"password": "Another-Secret-77"})
        self.assertEqual(response.status_code, 200)
        self.editor.refresh_from_db()
        self.assertTrue(self.editor.check_password("Another-Secret-77"))
        self.assertNotIn("Another-Secret-77", logs.output[0])

    def test_own_password(self):
        """Changing the own password keeps the session."""
        response = self.send("patch", user_url(self.admin), {"password": "Another-Secret-77", "last_name": "A"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(USERS_URL).status_code, 200)

    def test_invalid(self):
        """Invalid values are rejected; unknown users are 404."""
        response = self.send("patch", user_url(self.editor), {"username": "bad name!", "role": 1})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json()["details"]), {"username", "role"})
        unknown = uuid.uuid4()
        response = self.send("patch", user_url(unknown), {})
        self.assertEqual((response.status_code, response.json()), (404, {"error": f"No user with id {unknown}."}))
        self.assertEqual(self.send("delete", user_url(unknown)).status_code, 404)
        # Not a UUID, e.g. the numeric ids of before: no such URL
        for invalid in ("9999", str(self.editor.pk)[:-1], f"{self.editor.pk}x"):
            with self.subTest(invalid=invalid):
                response = self.send("patch", f"{USERS_URL}{invalid}/", {})
                self.assertEqual((response.status_code, response.json()), (404, {"error": "Not found."}))
        self.assertEqual(self.send("patch", user_url(self.editor), "[]").status_code, 400)

    def test_duplicate_email(self):
        """The email address of another user is rejected, ignoring the case; the own address can be kept."""
        self.editor.email = "editor@example.com"
        self.editor.save()
        response = self.send("patch", user_url(self.viewer), {"email": "EDITOR@example.com", "first_name": "V"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"email": ["The email address is already used by 'editor'."]})
        self.viewer.refresh_from_db()
        self.assertEqual((self.viewer.email, self.viewer.first_name), ("", ""))
        response = self.send("patch", user_url(self.editor), {"email": "Editor@Example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["email"], "Editor@Example.com")

    def test_guard_self(self):
        """An admin cannot deactivate themselves, nor demote themselves as the last active admin."""
        for body, message in (
            (
                {"role": "editor", "current_password": PASSWORD},
                "Cannot demote 'admin': it is the last active administrator.",
            ),
            ({"is_active": False}, "You cannot deactivate your own account."),
            (
                {"role": "viewer", "is_active": False, "current_password": PASSWORD},
                "You cannot deactivate your own account.",
            ),
        ):
            response = self.send("patch", user_url(self.admin), body)
            self.assertEqual(response.status_code, 409, body)
            self.assertEqual(response.json()["error"], message)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser and self.admin.is_active)
        # Keeping the own role is fine
        self.assertEqual(
            self.send("patch", user_url(self.admin), {"role": "admin", "is_active": True}).status_code, 200
        )

    def test_revision(self):
        """
        Two admins changing the role of the same user: the second change, based on the revision before the first one
        (If-Match), is refused with 412 and the current user; nothing is changed.
        """
        revision = self.client.get(USERS_URL).json()[2]["revision"]  # viewer
        # The first admin
        response = self.send("patch", user_url(self.viewer), {"role": "editor"}, HTTP_IF_MATCH=f'"{revision}"')
        self.assertEqual(response.status_code, 200)
        first = response.json()
        self.assertNotEqual(first["revision"], revision)
        # The second admin, based on the same revision
        with self.assertNoLogs("service", level="INFO"):
            response = self.send("patch", user_url(self.viewer), {"role": "admin"}, HTTP_IF_MATCH=f'"{revision}"')
        self.assertEqual(response.status_code, 412)
        self.assertEqual(response.json()["error"], "The user was changed by someone else.")
        self.assertEqual(response.json()["details"], first)
        self.viewer.refresh_from_db()
        self.assertEqual((self.viewer.is_staff, self.viewer.is_superuser), (True, False))
        # Based on the current revision, the quotes are optional; a weak tag counts like the strong one
        response = self.send("patch", user_url(self.viewer), {"role": "admin"}, HTTP_IF_MATCH=first["revision"])
        self.assertEqual(response.status_code, 200)
        current = response.json()["revision"]
        response = self.send("patch", user_url(self.viewer), {"first_name": "V"}, HTTP_IF_MATCH=f'W/"{current}"')
        self.assertEqual(response.status_code, 200)
        # Without the header the change is made regardless
        response = self.send("patch", user_url(self.viewer), {"role": "viewer"})
        self.assertEqual(response.json()["role"], "viewer")
        # Invalid values are reported first
        response = self.send("patch", user_url(self.viewer), {"role": "boss"}, HTTP_IF_MATCH=revision)
        self.assertEqual(response.status_code, 422)

    def test_revision_fields(self):
        """The revision follows the fields an admin changes, not the sign-in or the password."""
        revision = self.client.get(USERS_URL).json()[1]["revision"]  # editor
        self.editor.set_password("Another-Secret-77")
        self.editor.last_login = self.admin.last_login
        self.editor.save()
        self.assertEqual(self.client.get(USERS_URL).json()[1]["revision"], revision)
        changes = (
            {"email": "e@example.com"},
            {"last_name": "E"},
            {"is_active": False},
            {"role": "viewer"},
            {"username": "edgar"},
        )
        for change in changes:
            response = self.send("patch", user_url(self.editor), change)
            self.assertNotEqual(response.json()["revision"], revision, change)
            revision = response.json()["revision"]

    def test_revision_every_field(self):
        """
        Every change an admin makes, not only the role, is refused with 412 if it is based on an older revision; a new
        password alone is no conflict and does not change the revision.
        """
        stale = self.client.get(USERS_URL).json()[1]["revision"]  # editor
        response = self.send("patch", user_url(self.editor), {"email": "erin@example.com"}, HTTP_IF_MATCH=stale)
        self.assertEqual(response.status_code, 200)
        current = response.json()
        changes = (
            {"email": "dave@example.com"},
            {"first_name": "Carol", "last_name": "Smith"},
            {"username": "bob"},
            {"is_active": False},
            {"role": "viewer"},
        )
        for change in changes:
            response = self.send("patch", user_url(self.editor), change, HTTP_IF_MATCH=f'"{stale}"')
            self.assertEqual(response.status_code, 412, change)
            self.assertEqual(response.json()["details"], current, change)
        self.editor.refresh_from_db()
        self.assertEqual(
            (self.editor.email, self.editor.get_username(), self.editor.is_active, self.editor.is_staff),
            ("erin@example.com", "editor", True, True),
        )
        response = self.send(
            "patch", user_url(self.editor), {"password": "Alice-Secret-77"}, HTTP_IF_MATCH=current["revision"]
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["revision"], current["revision"])

    def test_demote_other_admin(self):
        """Another admin can be demoted while an active admin remains."""
        other = User.objects.create_user("other", password=PASSWORD, is_staff=True, is_superuser=True)
        self.assertEqual(self.send("patch", user_url(other), {"role": "editor"}).status_code, 200)


class RenameTests(UserApiTestCase):
    """An admin changes the username of a user, checked like the username of a new user."""

    def test_rename(self):
        """The new username is saved, logged with the old one and recorded as a change of the users."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", user_url(self.viewer), {"username": " vic ", "first_name": "Vic"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "vic")
        self.viewer.refresh_from_db()
        self.assertEqual(self.viewer.username, "vic")
        self.assertEqual(
            [line.split(":", 2)[2] for line in logs.output],
            [
                "service: admin changed user 'viewer': first_name, username",
                "service: admin renamed user 'viewer' to 'vic'",
            ],
        )
        self.assertEqual(last_change()["updated_by"], "admin")
        self.assertTrue(Client().login(username="vic", password=PASSWORD))
        self.assertFalse(Client().login(username="viewer", password=PASSWORD))

    def test_unchanged(self):
        """The own username, also in another spelling or with spaces around it, is no change."""
        for username in ("viewer", " viewer ", "\uff56iewer"):
            with self.assertNoLogs("service", level="INFO"):
                response = self.send("patch", user_url(self.viewer), {"username": username})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["username"], "viewer")
        self.assertEqual(last_change(), {"updated_at": None, "updated_by": None})

    def test_invalid(self):
        """A new username is validated like the username of a new user."""
        for username in ("", "  ", "bad name!", "x" * 151, None, 1):
            response = self.send("patch", user_url(self.viewer), {"username": username})
            self.assertEqual(response.status_code, 422, username)
            self.assertEqual(list(response.json()["details"]), ["username"])
        self.assertEqual(self.send("patch", user_url(self.viewer), {"username": "x" * 150}).status_code, 200)

    def test_taken(self):
        """The username of another user is rejected on the field, also in another spelling; another case is not."""
        for username in ("editor", "\uff45ditor"):
            response = self.send("patch", user_url(self.viewer), {"username": username, "first_name": "V"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["details"], {"username": ["A user named 'editor' already exists."]})
        self.viewer.refresh_from_db()
        self.assertEqual((self.viewer.username, self.viewer.first_name), ("viewer", ""))
        self.assertEqual(self.send("patch", user_url(self.viewer), {"username": "Editor"}).status_code, 200)

    def test_taken_race(self):
        """A username taken by a user saved at the same time is detected by the unique index."""
        with mock.patch.object(views, "username_in_use", return_value=None), self.assertNoLogs("service", "INFO"):
            response = self.send("patch", user_url(self.viewer), {"username": "editor"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"username": ["A user named 'editor' already exists."]})
        self.viewer.refresh_from_db()
        self.assertEqual(self.viewer.username, "viewer")
        self.assertEqual(last_change(), {"updated_at": None, "updated_by": None})

    def test_renamed_user_stays_signed_in(self):
        """A renamed user keeps their session; the page shows the new username."""
        client = Client()
        client.force_login(self.viewer)
        self.assertEqual(self.send("patch", user_url(self.viewer), {"username": "vic"}).status_code, 200)
        response = client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<dd class="mono" id="profile-username">vic</dd>', html=True)

    def test_own_username(self):
        """An admin may rename their own account and stays signed in as an admin."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", user_url(self.admin), {"username": "root"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(logs.output[-1].split(":", 2)[2], "service: admin renamed user 'admin' to 'root'")
        self.assertEqual(self.client.get(USERS_URL).status_code, 200)
        self.assertEqual(self.send("patch", user_url(self.viewer), {"first_name": "V"}).status_code, 200)
        self.assertEqual(last_change()["updated_by"], "root")


class OwnDemotionTests(UserApiTestCase):
    """An admin may demote their own account while another active admin is left, with their current password."""

    def setUp(self):
        super().setUp()
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        self.other = User.objects.create_user("other", password=PASSWORD, is_staff=True, is_superuser=True)

    def demote(self, **extra):
        """Demote the own account to editor."""
        return self.send("patch", user_url(self.admin), {"role": "editor", **extra})

    def assert_refused(self, response, message):
        """Refused with the error of the password; the admin stays admin."""
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"], message)
        self.assertEqual(response.json()["details"], {"current_password": [message]})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superuser)

    def test_demote_with_password(self):
        """Without the password or with a wrong one the change is refused; with it the admin is an editor."""
        for password in (None, "", 42):
            extra = {} if password is None else {"current_password": password}
            self.assert_refused(self.demote(**extra), views.OWN_ROLE_PASSWORD_REQUIRED)
        self.assert_refused(self.demote(current_password="wrong"), PASSWORD_INCORRECT)
        with self.assertLogs("service", level="INFO") as logs:
            response = self.demote(current_password=PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "editor")
        self.assertEqual(
            logs.output,
            [
                "INFO:service.views:service: admin changed user 'admin': role",
                "INFO:service.views:service: admin demoted their own account to editor",
            ],
        )
        self.assertNotIn(PASSWORD, "".join(logs.output))
        # No admin anymore: the next request of the admin pages is refused
        self.assertEqual(self.client.get(USERS_URL).status_code, 403)
        # The other admin needs no password to demote someone else, and one sent along is ignored
        self.client.force_login(self.other)
        self.assertEqual(self.send("patch", user_url(self.editor), {"role": "viewer"}).status_code, 200)
        response = self.send("patch", user_url(self.other), {"first_name": "O", "current_password": "wrong"})
        self.assertEqual(response.status_code, 200)

    def test_password_checks_limited(self):
        """The checks count against the limit of the profile, per user, the correct ones too."""
        self.assertEqual(self.demote(current_password=PASSWORD, is_active=False).status_code, 409)  # Not counted
        for _ in range(ratelimit.PASSWORD_CHECKS_PER_USER.limit - 1):
            self.assert_refused(self.demote(current_password="wrong"), PASSWORD_INCORRECT)
        self.assertTrue(ratelimit.PASSWORD_CHECKS_PER_USER.hit(str(self.admin.pk)))  # e.g. on the profile
        self.assert_refused(self.demote(current_password=PASSWORD), PASSWORD_TRIES_EXCEEDED)
        # Another user has their own count
        self.assertTrue(ratelimit.PASSWORD_CHECKS_PER_USER.hit(str(self.other.pk)))


class AdminQueueTests(TransactionTestCase):
    """Changes that can remove an admin are made one at a time (service.users.admin_change)."""

    def setUp(self):
        isolate_settings(self)
        self.alice = User.objects.create_user("alice", password=PASSWORD, is_staff=True, is_superuser=True)
        self.bob = User.objects.create_user("bob", password=PASSWORD, is_staff=True, is_superuser=True)

    def change_at_once(self, *changes):
        """Send the requests (actor, method, target, data) in threads, each waiting for the others after its check."""
        guard = views.guard_admin_change
        meet = threading.Barrier(len(changes), timeout=0.5)

        def checked(*args, **kwargs):
            reason = guard(*args, **kwargs)
            try:
                meet.wait()  # Without the queue, all requests pass the check before any of them writes
            except threading.BrokenBarrierError:
                pass  # The others wait for this one
            return reason

        responses = {}

        def send(client, actor, method, target, data):
            try:
                responses[actor.username] = getattr(client, method)(
                    user_url(target), data=data, content_type="application/json"
                )
            finally:
                connection.close()

        clients = []
        for actor, *_ in changes:
            clients.append(Client())
            clients[-1].force_login(actor)
        with mock.patch.object(views, "guard_admin_change", side_effect=checked):
            threads = [
                threading.Thread(target=send, args=(client, *change)) for client, change in zip(clients, changes)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        return responses

    def test_admins_demoting_each_other(self):
        """Two admins demoting each other at the same time: the second is refused, one admin is left."""
        responses = self.change_at_once(
            (self.alice, "patch", self.bob, '{"role": "viewer"}'),
            (self.bob, "patch", self.alice, '{"role": "viewer"}'),
        )
        self.assertEqual(sorted(response.status_code for response in responses.values()), [200, 403])
        refused = next(response for response in responses.values() if response.status_code == 403)
        self.assertEqual(refused.json()["error"], "Only administrators may use the admin settings.")
        self.assertEqual(User.objects.filter(is_superuser=True, is_active=True).count(), 1)

    def test_admins_demoting_themselves(self):
        """Two admins demoting their own accounts at the same time: the second is refused, one admin is left."""
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        body = f'{{"role": "editor", "current_password": "{PASSWORD}"}}'
        responses = self.change_at_once((self.alice, "patch", self.alice, body), (self.bob, "patch", self.bob, body))
        self.assertEqual(sorted(response.status_code for response in responses.values()), [200, 409])
        refused = next(response for response in responses.values() if response.status_code == 409)
        self.assertRegex(refused.json()["error"], "it is the last active administrator")
        self.assertEqual(User.objects.filter(is_superuser=True, is_active=True).count(), 1)

    def test_admins_deleting_each_other(self):
        """Two admins deleting each other at the same time: one admin is left."""
        responses = self.change_at_once(
            (self.alice, "delete", self.bob, ""),
            (self.bob, "delete", self.alice, ""),
        )
        self.assertEqual(sorted(response.status_code for response in responses.values()), [204, 403])
        self.assertEqual(User.objects.filter(is_superuser=True, is_active=True).count(), 1)


class DeleteTests(UserApiTestCase):
    """Deleting users."""

    def test_delete(self):
        """Users can be deleted; the change is logged."""
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("delete", user_url(self.editor))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.editor.pk).exists())
        self.assertIn("service: admin changed user 'editor': deleted", logs.output[0])

    def test_revision(self):
        """
        A delete based on an older revision of the user (If-Match) is refused with 412 and the current user, before the
        guard rails; with the current revision (or without the header) the user is deleted.
        """
        stale = self.client.get(USERS_URL).json()[1]["revision"]  # editor
        response = self.send("patch", user_url(self.editor), {"username": "carol"})
        current = response.json()
        with self.assertNoLogs("service", level="INFO"):
            response = self.send("delete", user_url(self.editor), HTTP_IF_MATCH=f'"{stale}"')
        self.assertEqual(response.status_code, 412)
        self.assertEqual(response.json()["error"], "The user was changed by someone else.")
        self.assertEqual(response.json()["details"], current)
        self.assertTrue(User.objects.filter(pk=self.editor.pk).exists())
        # Stale and refused by the guard rails: the stale revision is reported
        own = self.client.get(USERS_URL).json()[0]["revision"]  # admin
        self.send("patch", user_url(self.admin), {"first_name": "Alice"})
        self.assertEqual(self.send("delete", user_url(self.admin), HTTP_IF_MATCH=own).status_code, 412)
        response = self.send("delete", user_url(self.editor), HTTP_IF_MATCH=f'W/"{current["revision"]}"')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.editor.pk).exists())
        self.assertEqual(self.send("delete", user_url(self.viewer), HTTP_IF_MATCH="").status_code, 204)

    def test_delete_self(self):
        """An admin cannot delete themselves."""
        response = self.send("delete", user_url(self.admin))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "You cannot delete your own account.")
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())


class LastChangeTests(UserApiTestCase):
    """When and by whom the user accounts were last changed: creating, changing and deleting users counts."""

    def assert_changed_by(self, username):
        """The last change is recorded now, by the user."""
        change = last_change()
        self.assertEqual(change["updated_by"], username)
        self.assertIsNotNone(change["updated_at"])

    def test_nothing_changed_yet(self):
        """Without a change, both are None."""
        self.assertEqual(last_change(), {"updated_at": None, "updated_by": None})
        self.assertEqual(str(AccountsChange()), "Last change of the user accounts")

    def test_changes(self):
        """Every change of a user is recorded, also a refused one is not."""
        self.send("post", USERS_URL, {"username": "carol", "password": PASSWORD})
        self.assert_changed_by("admin")
        first = last_change()["updated_at"]
        self.assertEqual(self.send("patch", user_url(self.viewer), {"first_name": "Vic"}).status_code, 200)
        self.assert_changed_by("admin")
        self.assertGreaterEqual(last_change()["updated_at"], first)
        self.assertEqual(self.send("delete", user_url(self.admin)).status_code, 409)  # Refused: no change
        self.send("delete", user_url(self.editor))
        self.assert_changed_by("admin")

    def test_unchanged_user(self):
        """Saving a user without a change records nothing and logs nothing; only the changed fields are logged."""
        unchanged = {"role": "viewer", "first_name": "", "last_name": "", "email": "", "is_active": True}
        with self.assertNoLogs("service", level="INFO"):
            response = self.send("patch", user_url(self.viewer), unchanged)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["username"], "viewer")
        self.assertEqual(last_change(), {"updated_at": None, "updated_by": None})
        with self.assertLogs("service", level="INFO") as logs:
            response = self.send("patch", user_url(self.viewer), unchanged | {"first_name": "Vic", "role": "editor"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("service: admin changed user 'viewer': first_name, role", logs.output[0])
        self.assert_changed_by("admin")

    def test_deleted_author(self):
        """The author of the last change is unknown once deleted."""
        other = User.objects.create_superuser("other", password=PASSWORD)
        self.client.force_login(other)
        self.send("patch", user_url(self.viewer), {"last_name": "V"})
        self.assert_changed_by("other")
        self.client.force_login(self.admin)
        other.delete()
        self.assertIsNone(last_change()["updated_by"])
        self.assertIsNotNone(last_change()["updated_at"])


class RoleChangeTests(UserApiTestCase):
    """Each user tells when and by whom the role was last changed, for the users page of the other admins."""

    def role_change(self, user):
        """The `role_changed_at` and `role_changed_by` of the user in the list."""
        listed = next(item for item in self.client.get(USERS_URL).json() if item["id"] == str(user.pk))
        return listed["role_changed_at"], listed["role_changed_by"]

    def test_unknown_before_the_first_change(self):
        """A user whose role was never changed (with or without a profile) has neither."""
        self.assertEqual(self.role_change(self.viewer), (None, None))
        self.assertEqual(self.send("patch", user_url(self.viewer), {"email": "v@example.com"}).status_code, 200)
        self.assertTrue(UserProfile.objects.filter(user=self.viewer).exists())
        self.assertEqual(self.role_change(self.viewer), (None, None))

    def test_change_of_the_role(self):
        """Changing the role records the admin and the time; another change of the user keeps them."""
        bob = User.objects.create_superuser("bob", password=PASSWORD)
        self.client.force_login(bob)
        response = self.send("patch", user_url(self.viewer), {"role": "editor"})
        self.assertEqual(response.json()["role_changed_by"], "bob")
        at, by = self.role_change(self.viewer)
        self.assertEqual(by, "bob")
        self.assertIsNotNone(at)
        self.client.force_login(self.admin)
        self.send("patch", user_url(self.viewer), {"first_name": "Vic", "role": "editor"})
        self.assertEqual(self.role_change(self.viewer), (at, "bob"))
        self.send("patch", user_url(self.viewer), {"role": "viewer"})
        self.assertEqual(self.role_change(self.viewer)[1], "admin")
        # The admin is renamed: the current name; deleted: unknown
        bob.username = "robert"
        bob.save()
        self.client.force_login(bob)
        self.send("patch", user_url(self.viewer), {"role": "admin"})
        self.assertEqual(self.role_change(self.viewer)[1], "robert")
        self.client.force_login(self.admin)
        bob.delete()
        at, by = self.role_change(self.viewer)
        self.assertIsNone(by)
        self.assertIsNotNone(at)

    def test_refused_change(self):
        """A refused change of the role records nothing."""
        self.assertEqual(self.send("patch", user_url(self.admin), {"role": "viewer"}).status_code, 409)
        self.assertEqual(self.role_change(self.admin), (None, None))


class GuardTests(ApiTestCase):
    """The last active admin is protected whoever makes the change."""

    def test_last_admin(self):
        """The last active admin can never be demoted, deactivated or deleted."""
        actor = User(pk=uuid.uuid4(), username="ghost", is_superuser=True)
        for kwargs, action in (
            ({"role": "editor"}, "demote"),
            ({"is_active": False}, "deactivate"),
            ({"delete": True}, "delete"),
        ):
            self.assertEqual(
                guard_admin_change(actor, self.admin, **kwargs),
                f"Cannot {action} 'admin': it is the last active administrator.",
            )
        self.assertIsNone(guard_admin_change(actor, self.admin, role="admin", is_active=True))
        self.assertIsNone(guard_admin_change(actor, self.editor, role="viewer"))

    def test_other_active_admin(self):
        """With another active admin, an admin can be changed; inactive admins do not count."""
        other = User.objects.create_user("other", password=PASSWORD, is_superuser=True, is_active=False)
        actor = User(pk=uuid.uuid4(), username="ghost", is_superuser=True)
        self.assertIsNotNone(guard_admin_change(actor, self.admin, delete=True))
        other.is_active = True
        other.save()
        self.assertIsNone(guard_admin_change(actor, self.admin, delete=True))
        # An inactive admin is not protected
        inactive = User(pk=uuid.uuid4(), is_superuser=True, is_active=False)
        self.assertIsNone(guard_admin_change(actor, inactive, delete=True))
