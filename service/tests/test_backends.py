"""Tests of the authentication backend: signing in with the username or the email address."""

from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth import authenticate
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # The default user model
from django.test import TestCase

from service.backends import UsernameOrEmailBackend

PASSWORD = "Correct-Horse-42!"


class BackendTests(TestCase):
    """Users sign in with their username or their email address."""

    # Created in setUpTestData()
    alice: User
    bob: User

    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user("alice", email="Alice@Example.com", password=PASSWORD)
        cls.bob = User.objects.create_user("bob", email="bob@example.com", password="Bobs-Secret-77")

    def login(self, username, password=PASSWORD):
        """Authenticate through all configured backends."""
        return authenticate(None, username=username, password=password)

    def test_backend_is_configured(self):
        """The backend is the only one, so a user can always be identified by the same rules."""
        user = self.login("alice")
        self.assertEqual(user, self.alice)
        self.assertEqual(user.backend, "service.backends.UsernameOrEmailBackend")

    def test_passwords_are_hashed_with_argon2(self):
        """New passwords are stored as Argon2 hashes."""
        self.assertTrue(self.alice.password.startswith("argon2$argon2id$"), self.alice.password)

    def test_a_pbkdf2_hash_is_upgraded_to_argon2_on_sign_in(self):
        """A password hashed before the switch to Argon2 still works and is rehashed with Argon2 at the next sign in."""
        User.objects.filter(pk=self.bob.pk).update(password=make_password("Bobs-Secret-77", hasher="pbkdf2_sha256"))
        self.assertEqual(self.login("bob", "Bobs-Secret-77"), self.bob)
        self.bob.refresh_from_db()
        self.assertTrue(self.bob.password.startswith("argon2$argon2id$"), self.bob.password)
        self.assertEqual(self.login("bob", "Bobs-Secret-77"), self.bob)

    def test_username(self):
        """The username works as before: it is case-sensitive."""
        self.assertEqual(self.login("alice"), self.alice)
        self.assertIsNone(self.login("Alice"))
        self.assertIsNone(self.login("alice", "wrong"))

    def test_email(self):
        """The email address works too, ignoring the case."""
        for email in ("Alice@Example.com", "alice@example.com", "ALICE@EXAMPLE.COM"):
            self.assertEqual(self.login(email), self.alice, email)
        self.assertEqual(self.login("BOB@example.com", "Bobs-Secret-77"), self.bob)
        self.assertIsNone(self.login("alice@example.com", "wrong"))
        self.assertIsNone(self.login("alice@example.com", "Bobs-Secret-77"))

    def test_unknown(self):
        """Unknown usernames and email addresses are rejected."""
        self.assertIsNone(self.login("carol"))
        self.assertIsNone(self.login("carol@example.com"))
        self.assertIsNone(self.login(""))

    def test_username_wins(self):
        """If the input is the username of one user and the email address of another, it is the username."""
        mallory = User.objects.create_user("bob@example.com", password="Mallorys-Secret-77")
        self.assertEqual(self.login("bob@example.com", "Mallorys-Secret-77"), mallory)
        # No fall back to the email address when the password of the username does not match
        self.assertIsNone(self.login("bob@example.com", "Bobs-Secret-77"))
        self.assertEqual(self.login("BOB@example.com", "Bobs-Secret-77"), self.bob)

    def test_ambiguous_email(self):
        """An email address shared by several users that may sign in never matches; the backend does not guess."""
        twin = User.objects.create_user("alice2", email="alice@example.COM", password=PASSWORD)
        self.assertIsNone(self.login("alice@example.com"))
        self.assertEqual(self.login("alice"), self.alice)
        self.assertEqual(self.login("alice2"), twin)
        # An inactive user cannot sign in, so their address does not make it ambiguous
        twin.is_active = False
        twin.save()
        self.assertEqual(self.login("alice@example.com"), self.alice)

    def test_inactive(self):
        """Inactive users cannot sign in, neither with the username nor the email address."""
        self.alice.is_active = False
        self.alice.save()
        self.assertIsNone(self.login("alice"))
        self.assertIsNone(self.login("alice@example.com"))

    def test_users_without_email(self):
        """Users without an email address are not found by an empty or an at sign only input."""
        User.objects.create_user("carol", password=PASSWORD)
        User.objects.create_user("dave", password=PASSWORD)
        self.assertIsNone(self.login("@"))
        self.assertIsNone(self.login(" "))

    def test_missing_credentials(self):
        """Without username or password nobody is authenticated; the username can be given by its field name."""
        backend = UsernameOrEmailBackend()
        self.assertIsNone(backend.authenticate(None, password=PASSWORD))
        self.assertIsNone(backend.authenticate(None, username="alice"))
        self.assertEqual(backend.authenticate(None, **{User.USERNAME_FIELD: "alice", "password": PASSWORD}), self.alice)

    def test_timing(self):
        """The password hasher runs once for every attempt, whether or not the user exists."""
        for username in ("alice", "alice@example.com", "carol", "carol@example.com", "alice@example.com "):
            with (
                mock.patch.object(AbstractBaseUser, "set_password") as set_password,
                mock.patch.object(AbstractBaseUser, "check_password", return_value=False) as check_password,
            ):
                self.assertIsNone(self.login(username, "wrong"))
            self.assertEqual(set_password.call_count + check_password.call_count, 1, username)

    def test_ambiguous_email_timing(self):
        """An ambiguous email address runs the password hasher as well."""
        User.objects.create_user("alice2", email="alice@example.com", password=PASSWORD)
        with mock.patch.object(AbstractBaseUser, "set_password") as set_password:
            self.assertIsNone(self.login("alice@example.com"))
        set_password.assert_called_once_with(PASSWORD)

    def test_async(self):
        """The async API of Django uses the same rules."""
        backend = UsernameOrEmailBackend()
        aauthenticate = async_to_sync(backend.aauthenticate)
        self.assertEqual(aauthenticate(None, username="alice@example.com", password=PASSWORD), self.alice)
        self.assertEqual(aauthenticate(None, username="alice", password=PASSWORD), self.alice)
        self.assertIsNone(aauthenticate(None, username="alice@example.com", password="wrong"))

    def test_get_user(self):
        """Sessions load the user like ModelBackend does, inactive users are rejected."""
        backend = UsernameOrEmailBackend()
        self.assertEqual(backend.get_user(self.alice.pk), self.alice)
        self.alice.is_active = False
        self.alice.save()
        self.assertIsNone(backend.get_user(self.alice.pk))
