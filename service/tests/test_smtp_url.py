"""Tests of the URL of the SMTP server: its credentials replace the username and password settings."""

import os
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from service import effective, smtp_url
from service.models import ServiceSettings
from service.tests.helpers import DEFAULT_EMAIL, isolate_settings
from service.validation import InvalidValuesError, clean_values

SMTP_HOST = "smtp+ssl://mailer:s%40cret@mail.example.com"
SMTP_MASKED = "smtp+ssl://mailer:********@mail.example.com"


@override_settings(KRAKEN_EMAIL=DEFAULT_EMAIL)
class SmtpUrlCredentialsTests(TestCase):
    """The user and the password in the URL of the SMTP server replace the separate settings, like django-environ."""

    def setUp(self):
        isolate_settings(self)

    def store(self, **values):
        """Store values on the settings page, in the one row of the settings."""
        ServiceSettings.objects.update_or_create(pk=1, defaults=values)

    def test_settings(self):
        """The decoded credentials of the URL win; the parts it leaves out come from the separate settings."""
        self.store(email_host=SMTP_HOST, email_username="ui-user", email_password="ui-pw")
        config = effective.email_settings()
        self.assertEqual(
            (config["host"], config["port"], config["security"], config["username"], config["password"]),
            ("mail.example.com", 465, "SSL", "mailer", "s@cret"),
        )
        self.assertEqual(
            effective.overridden_fields(), {"email_username": "email_host", "email_password": "email_host"}
        )
        for url, expected, overridden in (
            ("smtp+tls://mailer@mail.example.com:2525", ("mailer", "ui-pw"), {"email_username": "email_host"}),
            ("smtp+tls://mailer:@mail.example.com", ("mailer", "ui-pw"), {"email_username": "email_host"}),
            ("smtp+tls://:p%2Bw@mail.example.com", ("ui-user", "p+w"), {"email_password": "email_host"}),
            ("smtp+tls://mail.example.com", ("ui-user", "ui-pw"), {}),
        ):
            self.store(email_host=url)
            config = effective.email_settings()
            self.assertEqual((config["username"], config["password"]), expected, url)
            self.assertEqual(effective.overridden_fields(), overridden, url)
        with mock.patch.dict(os.environ, {"SMTP_HOST": "smtp://env:p@ss/w+rd@mail.example.com\n"}):
            self.assertEqual(effective.value("email_host"), "smtp://env:p%40ss%2Fw%2Brd@mail.example.com")
            config = effective.email_settings()
            self.assertEqual((config["username"], config["password"]), ("env", "p@ss/w+rd"))
            self.assertEqual(effective.environment_errors(), {})
        # A user name that is an email address: its @ written as %40, or as is (the user information ends at the last @)
        for url in (
            "smtp+ssl://mail%40example.com:pw@mail.example.com",
            "smtp+ssl://mail@example.com:pw@mail.example.com",
        ):
            with mock.patch.dict(os.environ, {"SMTP_HOST": url}):
                self.assertEqual(effective.value("email_host"), "smtp+ssl://mail%40example.com:pw@mail.example.com")
                config = effective.email_settings()
                self.assertEqual(
                    (config["host"], config["username"], config["password"]),
                    ("mail.example.com", "mail@example.com", "pw"),
                )

    def test_question_mark_in_password(self):
        """
        The URL has no query string, so a ? in the password does not end the user information, even after a @ in the
        user name: the credentials are encoded and the password is masked.
        """
        stored = "smtp+ssl://mail%40example.com:p%3Fw%40d@mail.example.com"
        for url in ("smtp+ssl://mail@example.com:p?w@d@mail.example.com", stored):
            self.assertEqual(clean_values({"email_host": url}), {"email_host": stored})
            with mock.patch.dict(os.environ, {"SMTP_HOST": url}):
                self.assertEqual(effective.value("email_host"), stored)
                config = effective.email_settings()
                self.assertEqual(
                    (config["host"], config["username"], config["password"]),
                    ("mail.example.com", "mail@example.com", "p?w@d"),
                )
                fields = {field["name"]: field for field in effective.describe()}
                self.assertEqual(
                    fields["email_host"]["value"], "smtp+ssl://mail%40example.com:********@mail.example.com"
                )

    def test_describe_and_round_trip(self):
        """The password is masked; sent back unchanged it keeps the stored one, with other changes it is refused."""
        self.store(email_host=SMTP_HOST)
        fields = {field["name"]: field for field in effective.describe()}
        self.assertEqual(fields["email_host"]["value"], SMTP_MASKED)
        self.assertEqual(fields["email_username"]["overridden_by"], "email_host")
        self.assertEqual(fields["email_password"]["overridden_by"], "email_host")
        self.assertNotIn("s%40cret", str(fields))
        self.assertEqual(clean_values({"email_host": SMTP_MASKED}), {"email_host": SMTP_HOST})
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"email_host": "smtp+ssl://mailer:********@other.example.com"})
        self.assertIn("Enter the password in the URI again", context.exception.errors["email_host"][0])
        self.assertEqual(
            clean_values({"email_host": "smtp+ssl://mailer:n@w/pw@other.example.com:2465"}),
            {"email_host": "smtp+ssl://mailer:n%40w%2Fpw@other.example.com:2465"},
        )

    def test_parts_cannot_be_set(self):
        """A username or password given in the (new) URL cannot be set separately."""
        with self.assertRaises(InvalidValuesError) as context:
            clean_values({"email_host": SMTP_HOST, "email_username": "user", "email_password": "pw"})
        errors = context.exception.errors
        self.assertIn("Remove the user name from the host URL", errors["email_username"][0])
        self.assertIn("Remove the password from the host URL", errors["email_password"][0])
        self.store(email_host="smtp+ssl://mailer@mail.example.com")
        self.assertEqual(clean_values({"email_password": "pw"}), {"email_password": "pw"})

    def test_warning(self):
        """A warning without the password names the ignored settings."""
        self.store(email_host=SMTP_HOST, email_username="ui-user")
        with mock.patch.dict(os.environ, {"SMTP_HOST_PASSWORD": "env-pw"}):
            with self.assertLogs("service.effective", "WARNING") as logs:
                effective.warn_ignored_credentials()
        self.assertEqual(
            logs.output,
            [
                f"WARNING:service.effective:The URL of the SMTP server ({SMTP_MASKED}) contains the user name and "
                "password. They are used, the username stored on the settings page and SMTP_HOST_PASSWORD are ignored."
            ],
        )


class MaskTests(SimpleTestCase):
    """The password of the URL is masked; the URL has no query, so the user information ends at the last ``@``."""

    def test_mask(self):
        """Only the password is masked, also one with characters that were not encoded."""
        cases = {
            SMTP_HOST: SMTP_MASKED,
            "SMTP+TLS://mailer:pw@mail.example.com:2525": "SMTP+TLS://mailer:********@mail.example.com:2525",
            "smtp://mailer:pw@[2001:db8::25]": "smtp://mailer:********@[2001:db8::25]",
            "smtp://mailer:p@ss@mail.example.com": "smtp://mailer:********@mail.example.com",
            "smtp://mailer:pa/ss@mail.example.com": "smtp://mailer:********@mail.example.com",
            "smtp://mailer:p?w@x@mail.example.com": "smtp://mailer:********@mail.example.com",
            "smtp://mailer:p:w@mail.example.com": "smtp://mailer:********@mail.example.com",
            "smtp://mailer:pa\"s's <w>@mail.example.com": "smtp://mailer:********@mail.example.com",
            # Without a password, nothing is hidden.
            "smtp://mailer@mail.example.com": "smtp://mailer@mail.example.com",
            "smtp://mailer:@mail.example.com": "smtp://mailer:@mail.example.com",
            "smtp+ssl://mail.example.com": "smtp+ssl://mail.example.com",
            "smtps://mailer:pw@mail.example.com": "smtps://mailer:pw@mail.example.com",  # Not a scheme of the URL
        }
        for url, expected in cases.items():
            self.assertEqual(smtp_url.mask(url), expected, url)
        self.assertIsNone(smtp_url.mask(None))

    def test_is_masked(self):
        """A URL is masked if its password is the mask."""
        self.assertTrue(smtp_url.is_masked(SMTP_MASKED))
        self.assertFalse(smtp_url.is_masked("smtp+ssl://mailer:%2A%2A%2A%2A%2A%2A%2A%2A@mail.example.com"))
        self.assertFalse(smtp_url.is_masked(SMTP_HOST))
        self.assertFalse(smtp_url.is_masked("smtp+ssl://mail.example.com"))

    def test_encode(self):
        """Whitespace, quotes, angle brackets and a ``?`` in the credentials are percent-encoded, once."""
        encoded = smtp_url.encode_credentials("smtp://m<1>:pa\"s's\tw?x@y%@mail.example.com")
        self.assertEqual(encoded, "smtp://m%3C1%3E:pa%22s%27s%09w%3Fx%40y%25@mail.example.com")
        self.assertEqual(smtp_url.encode_credentials(encoded), encoded)
        self.assertEqual(smtp_url.mask(encoded), "smtp://m%3C1%3E:********@mail.example.com")

    def test_unmask(self):
        """The masked password is only kept if nothing else in the URL changes and there is a current password."""
        self.assertEqual(smtp_url.unmask(SMTP_MASKED, SMTP_HOST), SMTP_HOST)
        for new in ("smtp+ssl://mailer:new@other.example.com", "smtp+ssl://mailer@mail.example.com"):
            self.assertEqual(smtp_url.unmask(new, SMTP_HOST), new)
        for url, current in (
            ("smtp+ssl://admin:********@mail.example.com", SMTP_HOST),
            ("smtp+ssl://mailer:********@attacker.example.com", SMTP_HOST),
            ("smtp+ssl://mailer:********@mail.example.com:2465", SMTP_HOST),
            ("smtp://mailer:********@mail.example.com", SMTP_HOST),
            (SMTP_MASKED, "smtp+ssl://mailer@mail.example.com"),
            (SMTP_MASKED, "smtp+ssl://mailer:@mail.example.com"),
            (SMTP_MASKED, "smtp+ssl://mail.example.com"),
            (SMTP_MASKED, None),
        ):
            with self.subTest(url=url, current=current), self.assertRaisesRegex(ValueError, "only kept if nothing"):
                smtp_url.unmask(url, current)
