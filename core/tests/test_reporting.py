"""Tests of the filter of the error pages of debug mode (core.reporting): passwords in connection strings are hidden."""

import sys

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.views.debug import ExceptionReporter

from core.reporting import Masked, UrlCredentialsFilter, redact_urls

# The passwords are joined at runtime: the error page shows the source lines around the frames, i.e. of these tests.
MONGO, SMTP, PG, SETTING, REDIS, AMQP, PASSWORD, HEADER, EARLIER_KEY = (
    name + "-secret" for name in ("mongo", "smtp@p", "pg", "setting", "redis", "amqp", "pw", "header", "earlier-key")
)


class Connection:  # pylint: disable=too-few-public-methods
    """An object that shows its connection string in its representation, like many clients."""

    def __repr__(self):
        return f"Connection('postgres://reader:{PG}@data:5432/sensors')"


def error_page(**headers):
    """The HTML of the debug error page of an exception raised with connection strings in local variables."""
    request = RequestFactory().get("/", **headers)
    host = f"mongodb://kraken:{MONGO}@db-1,db-2/?replicaSet=rs0"  # pylint: disable=unused-variable
    hosts = {"smtp": f"smtp://mailer:{SMTP}@mail.example.com:587"}  # pylint: disable=unused-variable
    connection = Connection()  # pylint: disable=unused-variable
    plain = "mongodb://db-1:27017"  # pylint: disable=unused-variable
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return ExceptionReporter(request, *sys.exc_info()).get_traceback_html()


@override_settings(
    KRAKEN_CONFIG_DATABASE={"host": f"mongodb://kraken:{SETTING}@db/?authSource=admin", "password": PASSWORD},
    KRAKEN_CACHE_URL=f"redis://cache-user:{REDIS}@cache:6379/0",
    KRAKEN_HOSTS=[f"amqp://guest:{AMQP}@broker//"],
    SECRET_KEY_FALLBACKS=[EARLIER_KEY],
)
class DebugPageTests(SimpleTestCase):
    """The passwords of connection strings are masked on the error page, the rest stays visible."""

    def test_settings(self):
        """
        Passwords in URLs of the settings are masked, in nested dicts and lists too, and the user name is kept. The
        earlier secret keys are hidden.
        """
        page = error_page()
        for secret in (SETTING, REDIS, AMQP, PASSWORD, EARLIER_KEY):
            self.assertNotIn(secret, page)
        self.assertIn("mongodb://kraken:********@db/?authSource=admin", page)
        self.assertIn("redis://cache-user:********@cache:6379/0", page)

    def test_local_variables(self):
        """Passwords in local variables are masked, also inside a dict and in the representation of an object."""
        page = error_page()
        for secret in (MONGO, SMTP, PG):
            self.assertNotIn(secret, page)
        self.assertIn("mongodb://kraken:********@db-1,db-2/?replicaSet=rs0", page)
        self.assertIn("smtp://mailer:********@mail.example.com:587", page)
        self.assertIn("Connection(&#x27;postgres://reader:********@data:5432/sensors&#x27;)", page)
        self.assertIn("mongodb://db-1:27017", page)

    def test_request_headers(self):
        """Passwords in URLs of the request headers are masked."""
        page = error_page(HTTP_REFERER=f"https://someone:{HEADER}@kraken.example.com/")
        self.assertNotIn(HEADER, page)
        self.assertIn("https://someone:********@kraken.example.com/", page)


class FilterTests(SimpleTestCase):
    """The parts of the filter."""

    def test_redact_urls(self):
        """Only the password of each URL is replaced; URLs without one and other text are unchanged."""
        text = "a mongodb://u:p@h and http://example.com/a?b=c@d and smtps://u@h, 'x://y:z@w'"
        self.assertEqual(
            redact_urls(text),
            "a mongodb://u:********@h and http://example.com/a?b=c@d and smtps://u@h, 'x://y:********@w'",
        )

    def test_redact_quoted_password(self):
        """A password with a quote or an angle bracket is replaced as well, e.g. in a setting shown as it was given."""
        self.assertEqual(redact_urls("mongodb://u:pa\"s's<w>d@h/x"), "mongodb://u:********@h/x")
        self.assertEqual(
            redact_urls("{'host': 'smtp://u:pa\"ss@h', 'url': 'http://example.com/', 'to': 'a@b'}"),
            "{'host': 'smtp://u:********@h', 'url': 'http://example.com/', 'to': 'a@b'}",
        )

    def test_unchanged_variables(self):
        """Variables without a password in a URL are passed on as they are, masked ones as their masked text."""
        value = ["no url"]

        def frame():
            local = value  # pylint: disable=unused-variable
            secret = "mongodb://u:p@h"  # pylint: disable=unused-variable
            return sys._getframe()  # pylint: disable=protected-access

        variables = dict(UrlCredentialsFilter().get_traceback_frame_variables(None, frame()))
        self.assertIs(variables["local"], value)
        self.assertIsInstance(variables["secret"], Masked)
        self.assertEqual(repr(variables["secret"]), "'mongodb://u:********@h'")
