"""Tests of "Forgot your password?" (web.password_reset)."""

import re
import time
from datetime import datetime
from unittest import mock

from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.sessions.models import Session
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from core import ratelimit
from service import password_change, verification
from service.tests.helpers import DEFAULT_EMAIL, DEFAULT_WEB, isolate_settings
from service.tests.test_mail import CONFIGURED, run_now
from web import password_reset

PASSWORD = "Correct-Horse-42!"
NEW_PASSWORD = "Another-Horse-17!"
LINK = re.compile(r"https://kraken\.example\.com(/accounts/reset/[^/\s]+/[^/\s]+/)")


@override_settings(KRAKEN_EMAIL=CONFIGURED, KRAKEN_BASE_URL="https://kraken.example.com", KRAKEN_WEB=DEFAULT_WEB)
class PasswordResetTests(TestCase):
    """A link mailed to the confirmed address of an account sets a new password."""

    def setUp(self):
        isolate_settings(self)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        mail.outbox.clear()
        patcher = mock.patch("service.mail.run_in_background", side_effect=run_now)
        patcher.start()
        self.addCleanup(patcher.stop)
        users = get_user_model().objects
        self.alice = users.create_user("alice", email="alice@example.com", password=PASSWORD, first_name="Alice")
        self.url = reverse("password-reset")

    def ask(self, email="ALICE@example.com", **extra):
        """Ask for a link and return the response."""
        return self.client.post(self.url, {"email": email}, **extra)

    def link(self):
        """The path of the link of the last email."""
        match = LINK.search(str(mail.outbox[-1].body))
        assert match is not None
        return match.group(1)

    def test_login_page(self):
        """The login page offers the page only while emails can be sent; else the page says so."""
        self.assertContains(self.client.get(reverse("login")), f'<a href="{self.url}">Forgot your password?</a>')
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            response = self.client.get(reverse("login"))
            self.assertContains(response, "No account or forgot your password? Ask a Kraken admin.")
            self.assertNotContains(response, "Forgot your password?</a>")
            for response in (self.client.get(self.url), self.ask()):  # Also when the settings went while it was open
                self.assertContains(response, "The web interface cannot send emails right now.", status_code=503)
                self.assertContains(response, "Ask a Kraken admin", status_code=503)
            self.assertEqual(mail.outbox, [])

    def test_reset(self):
        """The link sets a new password once; the address is matched ignoring the case."""
        self.assertContains(self.client.get(self.url), "Send the link")
        with self.assertLogs("web.password_reset", "INFO") as logs:
            response = self.ask()
        self.assertRedirects(response, reverse("password-reset-done"))
        self.assertEqual(logs.output, ["INFO:web.password_reset:web: sent a password reset link to alice"])
        (sent,) = mail.outbox
        self.assertEqual((sent.to, sent.subject), (["alice@example.com"], password_reset.SUBJECT))
        self.assertIn("Hello Alice,", sent.body)
        self.assertIn("Kraken account alice.", sent.body)
        self.assertIn("Set a new password by opening this link within 30 minutes:\n", sent.body)
        self.assertContains(self.client.get(reverse("password-reset-done")), "If an account has this confirmed address")
        # Django replaces the token in the URL by one in the session
        page = self.client.get(self.link(), follow=True)
        self.assertContains(page, '<span class="mono">alice</span>')
        form_url = page.redirect_chain[-1][0]
        response = self.client.post(form_url, {"new_password1": "short", "new_password2": "short"})
        self.assertContains(response, "This password is too short.")
        with self.assertLogs("web.password_reset", "INFO") as logs:
            response = self.client.post(form_url, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertRedirects(response, reverse("password-reset-complete"))
        self.assertEqual(logs.output, ["INFO:web.password_reset:web: alice set a new password with a reset link"])
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.check_password(NEW_PASSWORD))
        self.assertContains(self.client.get(reverse("password-reset-complete")), "Your new password is set.")
        # Used once
        self.assertContains(
            self.client.get(self.link(), follow=True), "This link is invalid, has expired or was used already."
        )

    @override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=[".example.com"])
    def test_forged_subdomain(self):
        """
        Without KRAKEN_BASE_URL the link would use the host of the request. With every host below a domain allowed,
        another host of the domain could ask for a link that points to itself: no email is sent then.
        """
        response = self.ask(HTTP_HOST="evil.example.com")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(mail.outbox, [])
        with override_settings(ALLOWED_HOSTS=["kraken.example.com"]):
            self.assertRedirects(self.ask(HTTP_HOST="kraken.example.com"), reverse("password-reset-done"))
        self.assertIn("http://kraken.example.com/accounts/reset/", mail.outbox[0].body)

    def test_expired_link(self):
        """The link is void after 30 minutes."""
        self.ask()
        later = time.time() + 31 * 60
        with mock.patch("django.contrib.auth.tokens.PasswordResetTokenGenerator._now") as now:
            now.return_value = datetime.fromtimestamp(later)
            self.assertContains(
                self.client.get(self.link(), follow=True), "This link is invalid, has expired or was used already."
            )

    def test_deactivated(self):
        """The link is void while the account is deactivated, also one that was mailed before."""
        self.ask()
        users = get_user_model().objects.filter(pk=self.alice.pk)
        users.update(is_active=False)
        void = "This link is invalid, has expired or was used already."
        self.assertContains(self.client.get(self.link(), follow=True), void)
        users.update(is_active=True)
        self.assertNotContains(self.client.get(self.link(), follow=True), void)

    def test_no_link(self):
        """Unknown, shared, unconfirmed and inactive addresses get no email, but the same answer."""
        users = get_user_model().objects
        users.create_user("bob", email="bob@example.com", password=PASSWORD, is_active=False)
        users.create_user("carol", email="carol@example.com", password=PASSWORD)
        users.create_user("carol2", email="CAROL@example.com", password=PASSWORD)
        dave = users.create_user("dave", email="dave@example.com", password=PASSWORD)
        verification.set_verified(dave, False)
        users.create_user("erin", email="erin@example.com")  # No password
        for email in (
            "nobody@example.com",
            "bob@example.com",
            "carol@example.com",
            "dave@example.com",
            "erin@example.com",
        ):
            self.assertRedirects(self.ask(email), reverse("password-reset-done"), msg_prefix=email)
        self.assertEqual(mail.outbox, [])

    def test_invalid_address(self):
        """An invalid address is shown again with the error."""
        response = self.ask("not an address")
        self.assertContains(response, "Enter a valid email address.")
        self.assertContains(response, 'value="not an address" aria-invalid="true"')

    def test_limits(self):
        """3 requests per hour and client, 3 emails per hour and address."""
        for _ in range(3):
            self.ask()
        self.assertEqual(len(mail.outbox), 3)
        with self.assertLogs("web.password_reset", "WARNING") as logs:
            self.assertRedirects(self.ask(), reverse("password-reset-done"))
        self.assertEqual(
            logs.output, ["WARNING:web.password_reset:web: too many password reset requests from 127.0.0.1"]
        )
        with self.assertLogs("service.verification", "WARNING"):
            self.ask(REMOTE_ADDR="192.0.2.7")
        self.assertEqual(len(mail.outbox), 3)

    def test_admins_too(self):
        """Admins may reset their own password by email, too."""
        get_user_model().objects.filter(pk=self.alice.pk).update(is_superuser=True, is_staff=True)
        self.ask()
        self.assertEqual(len(mail.outbox), 1)

    def set_password(self):
        """Open the link of the last email and set the new password; return the response."""
        form_url = self.client.get(self.link(), follow=True).redirect_chain[-1][0]
        with self.assertLogs("web.password_reset", "INFO"):
            return self.client.post(form_url, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})

    def test_signed_in_as_the_user(self):
        """
        In a browser signed in as the user, the reset ends the login with a new session. Another request of the
        browser (e.g. a WebSocket) may end the old session meanwhile: the reset still succeeds.
        """
        self.client.force_login(self.alice)
        old_key = self.client.session.session_key
        self.ask()

        def end_old_session(*args, **kwargs):
            Session.objects.filter(session_key=old_key).delete()

        with mock.patch("realtime.signals.check_user_connections", side_effect=end_old_session):
            response = self.set_password()
        self.assertRedirects(response, reverse("password-reset-complete"), fetch_redirect_response=False)
        self.assertNotEqual(self.client.session.session_key, old_key)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_password_set_by_admin(self):
        """The user chose the new password: a password an admin set need no longer be changed."""
        password_change.set_must_change_password(self.alice, True)
        self.client.force_login(self.alice)  # The pages of the link stay open to a user who must change the password
        self.assertContains(self.client.get(self.url), "Send the link")
        self.ask()
        self.assertRedirects(self.set_password(), reverse("password-reset-complete"), fetch_redirect_response=False)
        self.alice.refresh_from_db()
        self.assertFalse(password_change.must_change_password(self.alice))

    def test_signed_in_as_another_user(self):
        """A browser signed in as another user stays signed in."""
        bob = get_user_model().objects.create_user("bob", password=PASSWORD)
        self.client.force_login(bob)
        old_key = self.client.session.session_key
        self.ask()
        self.assertRedirects(self.set_password(), reverse("password-reset-complete"), fetch_redirect_response=False)
        self.assertEqual(self.client.session.session_key, old_key)
        self.assertEqual(self.client.session[SESSION_KEY], str(bob.pk))

    def test_admin_change_during_reset(self):
        """A demotion made at the same moment stays; a new password and a deactivation by an admin void the link."""
        users = get_user_model().objects.filter(pk=self.alice.pk)
        users.update(is_staff=True, is_superuser=True)
        self.ask()
        form_url = self.client.get(self.link(), follow=True).redirect_chain[-1][0]
        passwords = {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}
        turn = password_reset.admin_change
        before = users.get().password
        changes = (
            ({"password": make_password(PASSWORD)}, 200),
            ({"is_active": False}, 200),
            ({"is_superuser": False}, 302),
        )
        for values, code in changes:
            with mock.patch("web.password_reset.admin_change") as admin_change:
                # The admin is first, then the request takes its turn
                admin_change.side_effect = lambda values=tuple(values.items()): users.update(**dict(values)) and turn()
                self.assertEqual(self.client.post(form_url, passwords).status_code, code)
            if code == 200:
                self.assertTrue(users.get().check_password(PASSWORD))
                users.update(password=before, is_active=True)  # The link is valid again
        self.assertFalse(users.get().is_superuser)
        self.assertTrue(users.get().check_password(NEW_PASSWORD))
