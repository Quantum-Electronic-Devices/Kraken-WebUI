"""Tests of the welcome email of a new user (service.welcome) and of POST users/ with it."""

import smtplib
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as django_mail
from django.test import RequestFactory, override_settings
from django.urls import clear_script_prefix, reverse, set_script_prefix

from core import ratelimit
from service import welcome
from service.password_change import must_change_password
from service.tests.base import PASSWORD, ApiTestCase
from service.tests.helpers import DEFAULT_EMAIL
from service.tests.test_mail import CONFIGURED

User = get_user_model()
USERS_URL = reverse("service:users")
LOGIN_URL = "https://kraken.example.com/accounts/login/"


@override_settings(
    KRAKEN_EMAIL=CONFIGURED,
    KRAKEN_BASE_URL="https://kraken.example.com",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class WelcomeApiTests(ApiTestCase):
    """An admin creates Bob and asks for the welcome email."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        django_mail.outbox.clear()

    def create(self, **extra):
        """Create Bob and return the response."""
        data = {"username": "bob", "password": PASSWORD, "first_name": "Bob", "email": "bob@example.com"} | extra
        return self.send("post", USERS_URL, data)

    def test_with_password(self):
        """The email names the username, the password and the login page; the password is never logged."""
        with self.assertLogs("service", "INFO") as logs:
            response = self.create(send_welcome=True, include_password=True)
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["welcome_email"], {"sent": True, "message": "Sent a welcome email to bob@example.com."})
        self.assertEqual(body["username"], "bob")
        self.assertTrue(body["must_change_password"])
        self.assertTrue(must_change_password(User.objects.get(username="bob")))
        (sent,) = django_mail.outbox
        self.assertEqual(
            (sent.to, sent.from_email, sent.subject),
            (["bob@example.com"], "Kraken <kraken@example.com>", "Your Kraken account"),
        )
        self.assertEqual(
            sent.body,
            "Hello Bob,\n\n"
            "an administrator created an account for you on the Kraken web interface.\n\n"
            "Username: bob\n"
            f"Password: {PASSWORD}\n\n"
            "Sign in here:\n\n"
            f"{LOGIN_URL}\n\n"
            "Please choose a new password when you sign in for the first time: Kraken asks you for it right away.\n",
        )
        self.assertEqual(
            logs.output,
            [
                "INFO:service.views:service: admin changed user 'bob': created, email, first_name, password, username",
                "INFO:service.welcome:service: admin sent the welcome email of 'bob'",
            ],
        )
        self.assertNotIn(PASSWORD, "\n".join(logs.output))
        self.assertNotContains(response, PASSWORD, status_code=201)

    def test_without_password(self):
        """Without the password the email tells who gives it; without a first name it greets the username."""
        response = self.create(send_welcome=True, first_name="")
        self.assertTrue(response.json()["welcome_email"]["sent"])
        (sent,) = django_mail.outbox
        self.assertTrue(sent.body.startswith("Hello bob,\n"))
        self.assertIn("Username: bob\n\nSign in here:", sent.body)
        self.assertNotIn("Password:", sent.body)
        self.assertNotIn(PASSWORD, sent.body)
        self.assertIn(LOGIN_URL, sent.body)
        self.assertIn(welcome.CHANGE_NOT_INCLUDED, sent.body)

    def test_not_asked_for(self):
        """Without send_welcome no email is sent and the answer has no result; include_password alone does nothing."""
        for extra in ({}, {"send_welcome": False, "include_password": True}):
            with self.subTest(extra=extra):
                response = self.create(**extra)
                self.assertEqual(response.status_code, 201)
                self.assertNotIn("welcome_email", response.json())
                User.objects.filter(username="bob").delete()
        self.assertEqual(django_mail.outbox, [])

    def test_invalid(self):
        """The options must be booleans; the email needs an address. Nothing is created."""
        response = self.create(send_welcome="yes", include_password=1)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["details"],
            {"send_welcome": ["Must be true or false."], "include_password": ["Must be true or false."]},
        )
        response = self.create(send_welcome=True, email="")
        self.assertEqual(response.json()["details"], {"send_welcome": [welcome.NO_ADDRESS]})
        response = self.create(send_welcome=True, email="nope")
        self.assertEqual(list(response.json()["details"]), ["email"])  # The address is the error, not the email
        self.assertFalse(User.objects.filter(username="bob").exists())
        self.assertEqual(django_mail.outbox, [])

    def test_not_configured(self):
        """Without an SMTP server the user is created and the answer tells that no email was sent."""
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            response = self.create(send_welcome=True)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json()["welcome_email"],
            {"sent": False, "message": "The welcome email was not sent: no SMTP server or no sender is set."},
        )
        self.assertTrue(User.objects.filter(username="bob").exists())
        self.assertEqual(django_mail.outbox, [])

    def test_unsafe_links(self):
        """No email while its links could point to another server."""
        with override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["*"]):
            response = self.create(send_welcome=True)
        message = response.json()["welcome_email"]["message"]
        self.assertTrue(message.startswith("The welcome email was not sent. Sending emails is turned off: "), message)
        self.assertEqual(django_mail.outbox, [])

    def test_limit_of_the_address(self):
        """The email counts against the limit of the address."""
        for _ in range(ratelimit.MAILS_PER_ADDRESS.limit):
            ratelimit.MAILS_PER_ADDRESS.hit("bob@example.com")
        with self.assertLogs("service.verification", "WARNING"):
            response = self.create(send_welcome=True, email="Bob@example.com")
        self.assertEqual(
            response.json()["welcome_email"]["message"],
            "The welcome email was not sent: Bob@example.com got too many emails within the hour.",
        )
        self.assertEqual(django_mail.outbox, [])

    def test_failure(self):
        """A failure of the SMTP server is reported and logged without the password; the user is created."""
        error = smtplib.SMTPRecipientsRefused({"bob@example.com": (550, b"No such user")})
        with (
            mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=error),
            self.assertLogs("service.welcome", "ERROR") as logs,
        ):
            response = self.create(send_welcome=True, include_password=True)
        self.assertEqual(response.status_code, 201)
        reason = "the server refused the recipient bob@example.com"
        message = f"The welcome email could not be sent through the SMTP server smtp.example.com:587: {reason}."
        self.assertEqual(response.json()["welcome_email"], {"sent": False, "message": message})
        self.assertEqual(
            logs.output,
            [
                "ERROR:service.welcome:service: admin cannot send the welcome email of 'bob' through "
                f"smtp.example.com:587: {reason}."
            ],
        )
        self.assertTrue(must_change_password(User.objects.get(username="bob")))


class WelcomeBodyTests(ApiTestCase):
    """The text of the email."""

    @override_settings(FORCE_SCRIPT_NAME="/kraken", KRAKEN_BASE_URL="https://example.com/kraken")
    def test_login_url_below_sub_path(self):
        """Served from a sub-path, the link of the login page has it once."""
        user = User(username="carol")
        set_script_prefix("/kraken/")
        self.addCleanup(clear_script_prefix)
        text = welcome.body(RequestFactory().get("/"), user, None)
        self.assertIn("\nhttps://example.com/kraken/accounts/login/\n", text)

    @override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["kraken.lab"])
    def test_login_url_of_the_request(self):
        """Without a base URL the link uses the host of the request."""
        text = welcome.body(RequestFactory().get("/", HTTP_HOST="kraken.lab"), User(username="dave"), "pw-of-dave")
        self.assertIn("\nhttp://kraken.lab/accounts/login/\n", text)
        self.assertIn("\nPassword: pw-of-dave\n", text)

    def test_repr(self):
        """The text and the settings of a prepared email are not shown, e.g. in an error report."""
        email = welcome.Welcome("erin@example.com", "erin", "Password: secret", {"password": "smtp-secret"})
        self.assertNotIn("secret", repr(email))
