"""Tests of the confirmation of email addresses (service.verification)."""

import re
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as django_mail
from django.core import signing
from django.test import RequestFactory, TestCase, override_settings

from core import ratelimit
from service import verification
from service.tests.helpers import DEFAULT_EMAIL, isolate_settings
from service.tests.test_mail import CONFIGURED, run_now


@override_settings(KRAKEN_EMAIL=CONFIGURED, KRAKEN_BASE_URL="https://kraken.example.com")
class VerificationTests(TestCase):
    """Addresses count as confirmed unless a user entered them and has not opened the link yet."""

    def setUp(self):
        isolate_settings(self)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        django_mail.outbox.clear()
        self.user = get_user_model().objects.create_user("alice", email="Alice@Example.com", first_name="Alice")
        patcher = mock.patch("service.mail.run_in_background", side_effect=run_now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_flag(self):
        """Without a profile the address counts as confirmed; the flag is stored."""
        self.assertTrue(verification.is_verified(self.user))
        verification.set_verified(self.user, False)
        self.assertFalse(verification.is_verified(self.user))
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        verification.set_verified(self.user, True)
        self.assertTrue(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        self.assertEqual(str(self.user.kraken_profile), "Profile of alice")

    def test_confirm(self):
        """A valid link confirms the address, also a second time."""
        verification.set_verified(self.user, False)
        token = verification.make_token(self.user)
        # Only reading the link confirms nothing
        self.assertEqual(verification.user_of(token), self.user)
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        self.assertEqual(verification.confirm(token), self.user)
        self.assertTrue(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        self.assertEqual(verification.confirm(token), self.user)

    def test_void_links(self):
        """Forged, expired and outdated links, and links of inactive users confirm nothing."""
        verification.set_verified(self.user, False)
        token = verification.make_token(self.user)
        self.assertIsNone(verification.confirm(token + "x"))
        self.assertIsNone(verification.confirm("garbage"))
        later = time.time() + verification.CONFIRMATION_MAX_AGE + 1
        with mock.patch("django.core.signing.time.time", return_value=later):
            self.assertIsNone(verification.confirm(token))
        self.user.email = "other@example.com"
        self.user.save()
        self.assertIsNone(verification.confirm(token))
        self.user.email = ""
        self.user.save()
        self.assertIsNone(verification.confirm(token))
        self.user.email = "Alice@example.com"  # The address of the link again
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(verification.confirm(token))
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))

    def test_letter_case(self):
        """A link only confirms the address it was made for, not one that differs in letter case."""
        verification.set_verified(self.user, False)
        mixed = verification.make_token(self.user)
        self.user.email = "alice@example.com"
        self.user.save()
        lower = verification.make_token(self.user)
        self.assertIsNone(verification.confirm(mixed))
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        self.user.email = "Alice@example.com"
        self.user.save()
        self.assertIsNone(verification.confirm(lower))
        self.assertFalse(verification.is_verified(get_user_model().objects.get(pk=self.user.pk)))
        self.assertEqual(verification.confirm(mixed), self.user)

    def test_send_confirmation(self):
        """The link is mailed to the address, at most three times per hour."""
        request = RequestFactory().get("/")
        self.user.last_name = "Call +1 555 0100 now"  # Text of the user's choice
        self.assertTrue(verification.send_confirmation(request, self.user))
        (sent,) = django_mail.outbox
        self.assertEqual((sent.to, sent.subject), (["Alice@example.com"], verification.CONFIRMATION_SUBJECT))
        # Greeted with the username: the address is not confirmed yet, so the name the user chose is not sent to it
        self.assertIn("Hello alice,", sent.body)
        self.assertNotIn("Call", sent.body)
        # The token embeds the second it was signed in: read it from the link instead of signing another one
        link = re.search(r"https://kraken\.example\.com/accounts/confirm-email/([^/\s]+)/\n", str(sent.body))
        assert link is not None
        self.assertEqual(
            signing.loads(link.group(1), salt=verification.SALT),
            {"user": str(self.user.pk), "email": "Alice@example.com"},
        )
        self.assertIn("Open this link within 24 hours and press Confirm:\n", sent.body)  # Opening it confirms nothing
        self.assertTrue(verification.send_confirmation(request, self.user))
        self.assertTrue(verification.send_confirmation(request, self.user))
        with self.assertLogs("service.verification", "WARNING") as logs:
            self.assertFalse(verification.send_confirmation(request, self.user))
        self.assertEqual(
            logs.output,
            ["WARNING:service.verification:Not sending another email to Alice@example.com within the hour."],
        )
        self.assertEqual(len(django_mail.outbox), 3)

    def test_limit_per_user(self):
        """A user gets at most five links per hour, to whatever addresses; other users are not affected."""
        request = RequestFactory().get("/")
        for number in range(5):
            self.user.email = f"stranger{number}@example.com"
            self.assertTrue(verification.send_confirmation(request, self.user))
        self.user.email = "stranger5@example.com"
        with self.assertLogs("service.verification", "WARNING") as logs:
            self.assertFalse(verification.send_confirmation(request, self.user))
        self.assertEqual(
            logs.output,
            ["WARNING:service.verification:Not sending another confirmation link for alice within the hour."],
        )
        self.assertEqual([sent.to for sent in django_mail.outbox], [[f"stranger{n}@example.com"] for n in range(5)])
        # The refused link does not count for the address
        other = get_user_model().objects.create_user("bob", email="stranger5@example.com")
        for _ in range(3):
            self.assertTrue(verification.send_confirmation(request, other))
        self.assertEqual(len(django_mail.outbox), 8)

    def test_send_without_settings(self):
        """Without an SMTP server, no link is sent and nothing is counted."""
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            self.assertFalse(verification.send_confirmation(RequestFactory().get("/"), self.user))
        self.assertEqual(django_mail.outbox, [])
        self.assertTrue(verification.allow_mail("alice@example.com"))
