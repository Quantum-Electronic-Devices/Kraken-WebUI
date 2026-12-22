"""Tests of the welcome email of a new user (service.welcome) and of POST users/<uuid>/welcome/."""

import asyncio
import smtplib
import threading
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail as django_mail
from django.core.mail.backends.locmem import EmailBackend
from django.test import AsyncRequestFactory, Client, RequestFactory, override_settings
from django.urls import clear_script_prefix, reverse, set_script_prefix

from core import ratelimit
from service import views, welcome
from service.password_change import must_change_password
from service.tests.base import PASSWORD, ApiTestCase
from service.tests.helpers import DEFAULT_EMAIL
from service.tests.test_mail import CONFIGURED
from service.users import PASSWORD_TRIES_EXCEEDED

User = get_user_model()
USERS_URL = reverse("service:users")
LOGIN_URL = "https://kraken.example.com/accounts/login/"


@override_settings(
    KRAKEN_EMAIL=CONFIGURED,
    KRAKEN_BASE_URL="https://kraken.example.com",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class WelcomeApiTests(ApiTestCase):
    """An admin creates Bob, then asks for the welcome email."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        ratelimit.reset_all()
        self.addCleanup(ratelimit.reset_all)
        django_mail.outbox.clear()
        name = {"first_name": "Bob", "last_name": "Baker"}
        data = {"username": "bob", "password": PASSWORD, "email": "bob@example.com", **name}
        response = self.send("post", USERS_URL, data)
        self.assertEqual(response.status_code, 201)
        self.bob = User.objects.get(username="bob")
        self.url = reverse("service:user-welcome", args=[self.bob.pk])

    def welcome(self, client=None, **data):
        """Ask for the welcome email of Bob and return the response."""
        return self.send("post", self.url, data, client=client)

    def test_create_sends_nothing(self):
        """Creating the user sends no email; the options of the welcome email are no fields of the user."""
        self.assertEqual(django_mail.outbox, [])
        self.assertTrue(must_change_password(self.bob))
        response = self.send("post", USERS_URL, {"username": "carol", "password": PASSWORD, "send_welcome": True})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"send_welcome": ["Unknown or read-only field."]})

    def test_with_password(self):
        """The email names the username, the password and the login page; the password is never logged."""
        with self.assertLogs("service", "INFO") as logs:
            response = self.welcome(include_password=True, password=PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"sent": True, "message": "Sent a welcome email to bob@example.com."})
        (sent,) = django_mail.outbox
        self.assertEqual(
            (sent.to, sent.from_email, sent.subject),
            (["bob@example.com"], "Kraken <kraken@example.com>", "Your Kraken account"),
        )
        self.assertEqual(
            sent.body,
            "Hello Bob Baker,\n\n"
            "an administrator created an account for you on the Kraken web interface.\n\n"
            "Username: bob\n"
            f"Password: {PASSWORD}\n\n"
            "Sign in here:\n\n"
            f"{LOGIN_URL}\n\n"
            "Please choose a new password when you sign in for the first time. Kraken will ask you to change it.\n",
        )
        self.assertEqual(logs.output, ["INFO:service.welcome:service: admin sent the welcome email of 'bob'"])
        self.assertNotContains(response, PASSWORD)

    def test_without_password(self):
        """Without the password the email tells who gives it; without a name it greets the username."""
        User.objects.filter(pk=self.bob.pk).update(first_name="", last_name="")
        for data in ({}, {"include_password": False, "password": "ignored"}):
            with self.subTest(data=data):
                django_mail.outbox.clear()
                response = self.welcome(**data)
                self.assertTrue(response.json()["sent"])
                (sent,) = django_mail.outbox
                self.assertTrue(sent.body.startswith("Hello bob,\n"))
                self.assertIn("Username: bob\n\nSign in here:", sent.body)
                self.assertNotIn("Password:", sent.body)
                self.assertNotIn(PASSWORD, sent.body)
                self.assertNotIn("ignored", sent.body)
                self.assertIn(LOGIN_URL, sent.body)
                self.assertIn(welcome.CHANGE_NOT_INCLUDED, sent.body)

    def test_wrong_password(self):
        """Only the current password of the user can be included: the email cannot carry any other text."""
        for data, details in (
            ({"include_password": True, "password": "Some-other-text-1"}, {"password": [welcome.WRONG_PASSWORD]}),
            ({"include_password": True}, {"password": ["The password to include is required."]}),
            ({"include_password": True, "password": 42}, {"password": ["The password to include is required."]}),
            ({"include_password": "yes"}, {"include_password": ["Must be true or false."]}),
            ({"subject": "Hi"}, {"subject": ["Unknown field."]}),
        ):
            with self.subTest(data=data):
                response = self.welcome(**data)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["details"], details)
                self.assertNotContains(response, "Some-other-text-1", status_code=422)
        response = self.send("post", self.url, "{")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(django_mail.outbox, [])

    def test_password_checks_are_limited(self):
        """The answer tells whether a password is the one of the user, so an admin gets only a few checks per user."""
        guess = {"include_password": True, "password": "Some-other-text-1"}
        for _ in range(ratelimit.WELCOME_PASSWORD_CHECKS.limit):
            self.assertEqual(self.welcome(**guess).json()["details"], {"password": [welcome.WRONG_PASSWORD]})
        with self.assertLogs("service.views", "WARNING") as logs:
            response = self.welcome(include_password=True, password=PASSWORD)  # Not even the right one
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"password": [PASSWORD_TRIES_EXCEEDED]})
        self.assertEqual(
            logs.output,
            ["WARNING:service.views:service: admin checked the password of 'bob' for a welcome email too often"],
        )
        self.assertEqual(django_mail.outbox, [])
        # The email without the password needs no check
        with self.assertLogs("service.welcome", "INFO"):
            self.assertTrue(self.welcome().json()["sent"])

    def test_no_address(self):
        """The user needs an email address."""
        User.objects.filter(pk=self.bob.pk).update(email="")
        response = self.welcome()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"], {"email": [welcome.NO_ADDRESS]})

    def test_unknown_user(self):
        """404 for an unknown user."""
        response = self.send("post", reverse("service:user-welcome", args=[uuid.uuid4()]), {})
        self.assertEqual(response.status_code, 404)

    def test_admins_only(self):
        """Only admins may send it, with POST only."""
        for user in (self.viewer, self.editor):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.welcome().status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(django_mail.outbox, [])

    def test_csrf(self):
        """The request needs the CSRF token, like the other endpoints."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(self.welcome(client=client).status_code, 403)
        self.assertEqual(django_mail.outbox, [])

    def test_not_configured(self):
        """Without an SMTP server the answer tells that no email was sent."""
        with override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL):
            response = self.welcome()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"sent": False, "message": "The welcome email was not sent: no SMTP server or no sender is set."},
        )
        self.assertEqual(django_mail.outbox, [])

    def test_unsafe_links(self):
        """No email while its links could point to another server."""
        with override_settings(KRAKEN_BASE_URL=None, ALLOWED_HOSTS=["*"]):
            response = self.welcome()
        message = response.json()["message"]
        self.assertTrue(message.startswith("The welcome email was not sent. Sending emails is turned off: "), message)
        self.assertEqual(django_mail.outbox, [])

    def test_limit_of_the_address(self):
        """The email counts against the limit of the address."""
        User.objects.filter(pk=self.bob.pk).update(email="Bob@example.com")
        for _ in range(ratelimit.MAILS_PER_ADDRESS.limit):
            ratelimit.MAILS_PER_ADDRESS.hit("bob@example.com")
        with self.assertLogs("service.verification", "WARNING"):
            response = self.welcome()
        self.assertEqual(
            response.json(),
            {
                "sent": False,
                "message": "The welcome email was not sent: Bob@example.com got too many emails within the hour.",
            },
        )
        self.assertEqual(django_mail.outbox, [])

    def test_failure(self):
        """A failure of the SMTP server is reported and logged without the password."""
        error = smtplib.SMTPRecipientsRefused({"bob@example.com": (550, b"No such user")})
        with (
            mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=error),
            self.assertLogs("service.welcome", "ERROR") as logs,
        ):
            response = self.welcome(include_password=True, password=PASSWORD)
        self.assertEqual(response.status_code, 200)
        reason = "the server refused the recipient bob@example.com"
        message = f"The welcome email could not be sent through the SMTP server smtp.example.com:587: {reason}."
        self.assertEqual(response.json(), {"sent": False, "message": message})
        self.assertEqual(
            logs.output,
            [
                "ERROR:service.welcome:service: admin cannot send the welcome email of 'bob' through "
                f"smtp.example.com:587: {reason}."
            ],
        )
        self.assertNotIn(PASSWORD, "\n".join(logs.output))

    async def test_admin_leaves_early(self):
        """The email is sent to the end if the admin leaves the page meanwhile: the server cancels the view then."""
        started, release = threading.Event(), threading.Event()
        send_messages = EmailBackend.send_messages

        def slow_send(backend, messages):
            started.set()
            release.wait()
            return send_messages(backend, messages)

        request = AsyncRequestFactory().post(self.url, "{}", content_type="application/json")
        request.auser = self.auser
        with mock.patch.object(EmailBackend, "send_messages", slow_send), self.assertLogs("service.welcome", "INFO"):
            view = asyncio.ensure_future(views.user_welcome(request, self.bob.pk))
            await asyncio.to_thread(started.wait)
            view.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await view
            self.assertEqual(django_mail.outbox, [])
            release.set()
            await asyncio.gather(*views._unfinished_welcomes)  # pylint: disable=protected-access
        (sent,) = django_mail.outbox
        self.assertEqual(sent.to, ["bob@example.com"])

    async def auser(self):
        """The admin, as request.auser() returns it."""
        return self.admin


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
