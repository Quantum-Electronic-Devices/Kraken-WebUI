"""The format of the log messages, see core.logformat."""

import json
import logging
import re
import time
from io import StringIO
from typing import Any
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils.log import configure_logging
from uvicorn.logging import TRACE_LOG_LEVEL

from core.logformat import TIME_FORMAT, LevelPrefixFormatter, RejectedHostFilter, RequestClientFilter

# The local time of the records and how the formatter writes it
CREATED = time.mktime((2026, 12, 16, 8, 40, 5, 0, 0, -1)) + 0.853
TIME = "2026-12-16 08:40:05.853 "
# The time of a record logged now
NOW = r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} "


def record(level: int, message: str = "The sensor data database is connected.", exc_info=None) -> logging.LogRecord:
    """A log record of ``level`` created at ``CREATED``."""
    entry = logging.LogRecord("service.datapool", level, __file__, 1, message, None, exc_info)
    entry.created = CREATED
    entry.msecs = 853.0
    return entry


class LevelPrefixFormatterTests(SimpleTestCase):
    """The messages look like those of uvicorn."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # uvicorn names its level 5 TRACE when it starts (uvicorn.config.Config), before the application logs anything,
        # and a level name cannot be removed again: the tests format a level without a colour as it is named then
        logging.addLevelName(TRACE_LOG_LEVEL, "TRACE")

    def test_plain(self):
        """Without colours the level and a colon are padded to the width of uvicorn."""
        formatter = LevelPrefixFormatter(use_colours=False)
        self.assertEqual(
            formatter.format(record(logging.INFO)), TIME + "INFO:     The sensor data database is connected."
        )
        self.assertEqual(formatter.format(record(logging.WARNING, "Offline")), TIME + "WARNING:  Offline")
        self.assertEqual(formatter.format(record(logging.CRITICAL, "Down")), TIME + "CRITICAL: Down")
        self.assertEqual(formatter.format(record(TRACE_LOG_LEVEL, "Custom")), TIME + "TRACE:    Custom")

    def test_colours(self):
        """With colours only the level name is coloured, and the record is not changed."""
        formatter = LevelPrefixFormatter(use_colours=True)
        entry = record(logging.ERROR, "Failed")
        self.assertEqual(formatter.format(entry), TIME + "\033[31mERROR\033[0m:    Failed")
        self.assertFalse(hasattr(entry, "levelprefix"))
        self.assertEqual(formatter.format(record(TRACE_LOG_LEVEL, "Custom")), TIME + "TRACE:    Custom")

    def test_colours_on_a_terminal(self):
        """By default the colours are used if stderr is a terminal."""
        for terminal in (True, False):
            with self.subTest(terminal=terminal), mock.patch("sys.stderr.isatty", return_value=terminal):
                self.assertEqual(LevelPrefixFormatter().use_colours, terminal)

    def test_exception(self):
        """The exception follows the message."""
        formatter = LevelPrefixFormatter(use_colours=False)
        error = ValueError("bad")
        entry = record(logging.ERROR, "Failed", (ValueError, error, None))
        self.assertEqual(formatter.format(entry), TIME + "ERROR:    Failed\nValueError: bad")

    def test_settings(self):
        """The console handler of the settings uses the formatter."""
        logging_config: dict[str, Any] = settings.LOGGING
        self.assertEqual(logging_config["handlers"]["console"]["formatter"], "level_prefix")
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(LevelPrefixFormatter(use_colours=False))
        logger = logging.getLogger("core.tests.logformat")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        logger.propagate = False
        self.addCleanup(setattr, logger, "propagate", True)
        logger.warning("The sensor data database is offline: %s", "refused")
        self.assertRegex(
            stream.getvalue(), NOW + re.escape("WARNING:  The sensor data database is offline: refused") + "\n$"
        )

    def test_uvicorn(self):
        """The log config of uvicorn gives its lines the time and level prefix, each logged once, access to stdout."""
        with open(settings.BASE_DIR / "config" / "uvicorn_logging.json", encoding="utf-8") as file:
            config = json.load(file)
        self.assertEqual(config["formatters"]["level_prefix"]["()"], "core.logformat.LevelPrefixFormatter")
        self.assertFalse(config["disable_existing_loggers"])
        self.assertEqual(config["handlers"]["default"]["formatter"], "level_prefix")
        # The access log keeps the formatter of uvicorn (status phrase and colours) with the time of the others
        access = config["formatters"][config["handlers"]["access"]["formatter"]]
        self.assertEqual(access["()"], "uvicorn.logging.AccessFormatter")
        self.assertTrue(access["fmt"].startswith("%(asctime)s.%(msecs)03d %(levelprefix)s "))
        self.assertEqual(access["datefmt"], TIME_FORMAT)
        self.assertEqual(config["handlers"]["access"]["stream"], "ext://sys.stdout")
        self.assertFalse(config["loggers"]["uvicorn"]["propagate"])
        self.assertFalse(config["loggers"]["uvicorn.access"]["propagate"])
        self.assertEqual(config["loggers"]["uvicorn.access"]["level"], "INFO")


class RejectedHostFilterTests(SimpleTestCase):
    """A request for a host name that is not allowed is one warning without the traceback."""

    def test_request(self):
        """The request is answered with 400 and logged as a warning that names DJANGO_ALLOWED_HOSTS."""
        with self.assertLogs("django.security.DisallowedHost", "WARNING") as logs:
            response = self.client.get("/health/", headers={"host": "hal45:8000"})
        self.assertEqual(response.status_code, 400)
        [rejected] = logs.records
        self.assertEqual(rejected.levelno, logging.WARNING)
        self.assertIsNone(rejected.exc_info)
        self.assertRegex(
            LevelPrefixFormatter(use_colours=False).format(rejected),
            NOW
            + re.escape(
                "WARNING:  Invalid HTTP_HOST header: 'hal45:8000'. You may need to add 'hal45' to DJANGO_ALLOWED_HOSTS."
                " (127.0.0.1)"
            )
            + "$",
        )

    def test_level(self):
        """The warning is dropped if the log level of the logger is above it, e.g. LOG_LEVEL=ERROR."""
        logger = logging.getLogger("django.security.DisallowedHost")
        rejected = logging.LogRecord(logger.name, logging.ERROR, __file__, 1, "Invalid HTTP_HOST header", None, None)
        self.addCleanup(logger.setLevel, logger.level)  # setLevel() also clears the cache of isEnabledFor()
        logger.setLevel(logging.ERROR)
        self.assertFalse(RejectedHostFilter().filter(rejected))
        logger.setLevel(logging.WARNING)
        self.assertTrue(RejectedHostFilter().filter(rejected))


class DjangoHandlerTests(SimpleTestCase):
    """Django's messages are written once, by the handler of the application."""

    def test_no_console_handler(self):
        """
        Django gives its logger a console handler of its own, which writes in debug mode: every message of Django
        would be logged twice, once without the time. It is removed when the logging is set up.
        """
        configure_logging(settings.LOGGING_CONFIG, settings.LOGGING)  # Like django.setup()
        logger = logging.getLogger("django")
        self.assertEqual([handler for handler in logger.handlers if isinstance(handler, logging.StreamHandler)], [])
        self.assertTrue(logger.propagate)  # To the handler of the root logger
        # The level of Django's messages is kept
        self.assertEqual(logger.level, logging.INFO)


class RequestClientFilterTests(TestCase):
    """The messages about a request name the user, if the request loaded it, and the address of the client."""

    def record(self, request=None):
        """A record like those of django.request, with the request if given."""
        made = logging.LogRecord("django.request", logging.WARNING, __file__, 1, "Forbidden: %s", ("/x/",), None)
        if request is not None:
            made.request = request
        return made

    def test_request(self):
        """A viewer opening an admin page: the warning names the user and the address."""
        user = get_user_model().objects.create_user("alice", password="pw-123456!")
        self.client.force_login(user)
        with self.assertLogs("django.request", "WARNING") as logs:
            self.assertEqual(self.client.get("/admin/settings/", REMOTE_ADDR="203.0.113.7").status_code, 403)
        expected = "WARNING:django.request:Forbidden: /admin/settings/ (user alice, 203.0.113.7)"
        self.assertEqual(logs.output, [expected])

    def test_record(self):
        """Without a loaded user only the address; a record without a request is kept as it is."""
        request = RequestFactory().get("/x/")
        named = self.record(request)
        self.assertTrue(RequestClientFilter().filter(named))
        self.assertEqual(named.getMessage(), "Forbidden: /x/ (127.0.0.1)")
        setattr(request, "_cached_user", AnonymousUser())  # As Django caches it on the request
        named = self.record(request)
        RequestClientFilter().filter(named)
        self.assertEqual(named.getMessage(), "Forbidden: /x/ (not signed in, 127.0.0.1)")
        del request.META["REMOTE_ADDR"]
        delattr(request, "_cached_user")
        for unnamed in (self.record(request), self.record()):
            self.assertTrue(RequestClientFilter().filter(unnamed))
            self.assertEqual(unnamed.getMessage(), "Forbidden: /x/")
