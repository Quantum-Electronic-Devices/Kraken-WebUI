"""Tests of sending emails (service.mail) and of the sender setting."""

import smtplib
import socket
import ssl
import threading
from unittest import mock

from django.core import mail as django_mail
from django.test import RequestFactory, TestCase, override_settings

from service import mail
from service.models import ServiceSettings
from service.tests.helpers import DEFAULT_EMAIL, isolate_settings
from service.validation import InvalidValuesError, clean_values

# The settings layer (KRAKEN_EMAIL) and the effective settings it gives (service.effective.email_settings)
CONFIGURED = DEFAULT_EMAIL | {"host": "smtp+tls://smtp.example.com", "sender": "Kraken <kraken@example.com>"}
EFFECTIVE = CONFIGURED | {"host": "smtp.example.com", "port": 587, "security": "STARTTLS"}


def run_now(function):
    """Run the function of :func:`service.mail.run_in_background` at once, in the test's thread."""
    function()


@override_settings(KRAKEN_EMAIL=CONFIGURED, KRAKEN_BASE_URL=None)
class MailTests(TestCase):
    """The settings of the SMTP server are read for every email."""

    def setUp(self):
        isolate_settings(self)
        django_mail.outbox.clear()

    def test_is_configured(self):
        """A host and a sender are needed; the settings page overrides the default."""
        self.assertTrue(mail.is_configured())
        self.assertFalse(mail.is_configured(EFFECTIVE | {"sender": None}))
        self.assertFalse(mail.is_configured(EFFECTIVE | {"host": None}))
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            self.assertFalse(mail.is_configured())
            ServiceSettings.objects.create(email_host="smtp://ui.example.com", email_from="ui@example.com")
            self.assertTrue(mail.is_configured())

    def test_link_host_error(self):
        """Emails, no KRAKEN_BASE_URL and any allowed host: the links can be forged, so emails are turned off."""
        with override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["*"]):
            error = mail.link_host_error()
            assert error is not None
            self.assertTrue(error.startswith("Sending emails is turned off: "))
            self.assertIn("Set KRAKEN_BASE_URL to the address of the web interface", error)
            self.assertIn("or DJANGO_ALLOWED_HOSTS to its host names", error)
            with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
                self.assertIsNone(mail.link_host_error())  # No emails set up
        with override_settings(KRAKEN_BASE_URL="https://kraken.example.com", ALLOWED_HOSTS=["*"]):
            self.assertIsNone(mail.link_host_error())
        with override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["kraken.example.com"]):
            self.assertIsNone(mail.link_host_error())

    def test_subdomains_turn_emails_off(self):
        """Every host below a domain allowed: another host of the domain could forge the links, so no email is sent."""
        with override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["kraken.example.com", ".example.com"]):
            reason = mail.MAIL_LINKS_UNSAFE_SUBDOMAINS.format(domain=".example.com")
            self.assertEqual(mail.link_host_error(), reason)
            self.assertFalse(mail.is_configured())
            with self.assertLogs("service.mail", "ERROR") as logs:
                self.assertFalse(mail.send("bob@example.com", "Subject", "Body"))
            self.assertEqual(logs.records[0].getMessage(), f"Cannot send the email 'Subject'. {reason}")
            with self.assertRaisesMessage(ValueError, reason):
                mail.send_now("bob@example.com", "Subject", "Body")
            self.assertEqual(django_mail.outbox, [])
        with override_settings(KRAKEN_BASE_URL="https://kraken.example.com", ALLOWED_HOSTS=[".example.com"]):
            self.assertIsNone(mail.link_host_error())
            self.assertTrue(mail.is_configured())

    def test_missing_sender_warning(self):
        """An SMTP server without a sender is warned about; without a server, or with a sender, it is not."""
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL | {"host": "smtp://smtp.example.com"}):
            warning = mail.missing_sender_warning()
            assert warning is not None
            self.assertTrue(warning.startswith("Sending emails is turned off: an SMTP server is set"))
            self.assertIn("Set SMTP_FROM or the sender on the settings page", warning)
            # The sender may come from the settings page as well
            ServiceSettings.objects.create(email_from="ui@example.com")
            self.assertIsNone(mail.missing_sender_warning())
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            self.assertIsNone(mail.missing_sender_warning())

    @override_settings(ALLOWED_HOSTS=["*"])
    def test_unsafe_links_turn_emails_off(self):
        """While the links could point to another server, no email is sent, not even the test email."""
        self.assertTrue(mail.is_mail_links_unsafe())
        self.assertFalse(mail.is_configured())
        with self.assertLogs("service.mail", "ERROR") as logs:
            self.assertFalse(mail.send("bob@example.com", "Subject", "Body"))
        self.assertEqual(logs.records[0].getMessage(), f"Cannot send the email 'Subject'. {mail.MAIL_LINKS_UNSAFE}")
        with self.assertRaisesMessage(ValueError, mail.MAIL_LINKS_UNSAFE):
            mail.send_now("bob@example.com", "Subject", "Body")
        self.assertEqual(django_mail.outbox, [])
        with override_settings(KRAKEN_BASE_URL="https://kraken.example.com"):
            self.assertFalse(mail.is_mail_links_unsafe())
            self.assertTrue(mail.is_configured())

    def test_send_now(self):
        """The email is sent at once with the sender of the settings; without a host it is refused."""
        mail.send_now("bob@example.com", "Subject", "Body")
        (sent,) = django_mail.outbox
        self.assertEqual(
            (sent.to, sent.from_email, sent.subject, sent.body),
            (["bob@example.com"], "Kraken <kraken@example.com>", "Subject", "Body"),
        )
        with self.assertRaisesMessage(ValueError, "Set the SMTP server and the sender first."):
            mail.send_now("bob@example.com", "Subject", "Body", EFFECTIVE | {"host": None})

    def test_connection(self):
        """The connection gets the settings of the SMTP server."""
        config = EFFECTIVE | {"security": "SSL", "port": 465, "username": "u", "password": "p", "timeout": 3.0}
        with mock.patch("service.mail.get_connection") as get_connection:
            mail.send_now("bob@example.com", "Subject", "Body", config)
        get_connection.assert_called_once_with(
            host="smtp.example.com", port=465, username="u", password="p", use_tls=False, use_ssl=True, timeout=3.0
        )
        with mock.patch("service.mail.get_connection") as get_connection:
            mail.send_now("bob@example.com", "Subject", "Body")
        self.assertEqual(
            (get_connection.call_args.kwargs["use_tls"], get_connection.call_args.kwargs["username"]), (True, "")
        )

    def test_send_in_background(self):
        """The email is sent in a thread of its own; the result is logged."""
        threads = []
        run_in_background = mail.run_in_background

        def start(function):
            thread = run_in_background(function)
            threads.append(thread)
            return thread

        with (
            mock.patch("service.mail.run_in_background", side_effect=start),
            self.assertLogs("service.mail", "INFO") as logs,
        ):
            self.assertTrue(mail.send("bob@example.com", "Subject", "Body"))
            threads[0].join()
        self.assertNotEqual(threads[0], threading.current_thread())
        self.assertTrue(threads[0].daemon)
        self.assertEqual(logs.output, ["INFO:service.mail:Sent the email 'Subject'."])
        self.assertEqual(len(django_mail.outbox), 1)

    def test_send_failure(self):
        """A failure is logged, not raised."""
        with (
            mock.patch("service.mail.run_in_background", side_effect=run_now),
            mock.patch(
                "django.core.mail.backends.locmem.EmailBackend.send_messages",
                side_effect=socket.gaierror(socket.EAI_NONAME, "Name or service not known"),
            ),
            self.assertLogs("service.mail", "ERROR") as logs,
        ):
            self.assertTrue(mail.send("bob@example.com", "Subject", "Body"))
        self.assertEqual(
            logs.output,
            [
                "ERROR:service.mail:Cannot send the email 'Subject' through the SMTP server smtp.example.com:587: "
                "the hostname smtp.example.com is unknown."
            ],
        )

    def test_describe_error(self):
        """The errors of smtplib, ssl and socket in words; others with their type."""
        expired = ssl.SSLCertVerificationError(1, "certificate verify failed")
        expired.verify_message = "certificate has expired"  # Set by the ssl module
        wrong_version = ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number")
        wrong_version.reason = "WRONG_VERSION_NUMBER"
        cases = [
            (
                smtplib.SMTPSenderRefused(553, b"5.7.1 Not yours", "kraken@example.com"),
                None,
                "the server refused the sender kraken@example.com (553 5.7.1 Not yours)",
            ),
            (
                smtplib.SMTPRecipientsRefused({"a@x": (550, b"No"), "b@x": (550, b"No")}),
                None,
                "the server refused the recipient a@x, b@x",
            ),
            (
                smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
                None,
                "the server closed the connection",
            ),
            (socket.gaierror(socket.EAI_NONAME, "Name or service not known"), None, "the hostname is unknown"),
            (TimeoutError(), None, "the server did not answer in time"),
            (expired, None, "the certificate of the server is not valid: certificate has expired"),
            (ssl.SSLCertVerificationError(1, "x"), None, "the certificate of the server is not valid: x"),
            (wrong_version, None, "the encryption failed: WRONG_VERSION_NUMBER"),
            (ssl.SSLError(1, "x"), None, "the encryption failed: x"),
            (OSError(101, "Network is unreachable"), None, "network is unreachable"),
            (OSError("down"), None, "OSError: down"),
            (RuntimeError(), None, "RuntimeError"),
        ]
        for exc, host, text in cases:
            self.assertEqual(mail.describe_error(exc, host), text, msg=repr(exc))

    def test_send_without_settings(self):
        """Without a host and a sender, nothing is sent."""
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL), self.assertLogs("service.mail", "WARNING") as logs:
            self.assertFalse(mail.send("bob@example.com", "Subject", "Body"))
        self.assertIn("no SMTP server or no sender is set", logs.output[0])
        self.assertEqual(django_mail.outbox, [])

    @override_settings(ALLOWED_HOSTS=["kraken.lab"])
    def test_absolute_url(self):
        """The base URL if set, else the host of the request."""
        request = RequestFactory().get("/", HTTP_HOST="kraken.lab:8000")
        self.assertEqual(mail.absolute_url(request, "/accounts/x/"), "http://kraken.lab:8000/accounts/x/")
        with override_settings(KRAKEN_BASE_URL="https://kraken.example.com/"):
            self.assertEqual(mail.absolute_url(request, "/accounts/x/"), "https://kraken.example.com/accounts/x/")

    @override_settings(FORCE_SCRIPT_NAME="/kraken")
    def test_absolute_url_below_sub_path(self):
        """Served from a sub-path, the base URL may name it or not: the path starts with it already."""
        request = RequestFactory().get("/")
        for base in ("https://example.com", "https://example.com/kraken", "https://example.com/kraken/"):
            with self.subTest(base=base), override_settings(KRAKEN_BASE_URL=base):
                self.assertEqual(mail.absolute_url(request, "/kraken/x/"), "https://example.com/kraken/x/")


class SenderTests(TestCase):
    """The sender is an address, optionally with a name."""

    def setUp(self):
        isolate_settings(self)

    def test_clean(self):
        """Valid senders are normalized, invalid ones refused, an empty one clears the setting."""
        self.assertEqual(
            clean_values({"email_from": " Kraken  <kraken@example.com> "}),
            {"email_from": "Kraken <kraken@example.com>"},
        )
        self.assertEqual(clean_values({"email_from": "kraken@example.com"}), {"email_from": "kraken@example.com"})
        self.assertEqual(clean_values({"email_from": "  "}), {"email_from": None})
        for sender in ("not an address", "Kraken <kraken@>", "a@b.c, d@e.f"):
            with self.assertRaises(InvalidValuesError, msg=sender):
                clean_values({"email_from": sender})
