"""Tests of "Forgot your password?" (web.password_reset)."""

import re
import time
from datetime import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from service import verification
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
        for limit in (password_reset.REQUESTS_PER_IP, verification.MAILS_PER_ADDRESS):
            limit.reset()
            self.addCleanup(limit.reset)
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
        """The login page offers the page only while emails can be sent."""
        self.assertContains(self.client.get(reverse("login")), f'<a href="{self.url}">Forgot your password?</a>')
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            response = self.client.get(reverse("login"))
            self.assertContains(response, "No account or forgot your password? Ask a Kraken admin.")
            self.assertNotContains(response, "Forgot your password?</a>")
            self.assertEqual(self.client.get(self.url).status_code, 404)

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
        self.assertContains(self.client.get(self.link(), follow=True), "This link is invalid or has expired")

    def test_expired_link(self):
        """The link is void after 30 minutes."""
        self.ask()
        later = time.time() + 31 * 60
        with mock.patch("django.contrib.auth.tokens.PasswordResetTokenGenerator._now") as now:
            now.return_value = datetime.fromtimestamp(later)
            self.assertContains(self.client.get(self.link(), follow=True), "This link is invalid or has expired")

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
