"""The format of the log messages, see core.logformat."""

import logging
from io import StringIO
from typing import Any
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from core.logformat import LevelPrefixFormatter, RejectedHostFilter


def record(level: int, message: str = "The sensor data database is connected.") -> logging.LogRecord:
    """A log record of ``level``."""
    return logging.LogRecord("service.datapool", level, __file__, 1, message, None, None)


class LevelPrefixFormatterTests(SimpleTestCase):
    """The messages look like those of uvicorn."""

    def test_plain(self):
        """Without colours the level and a colon are padded to the width of uvicorn."""
        formatter = LevelPrefixFormatter(use_colours=False)
        self.assertEqual(formatter.format(record(logging.INFO)), "INFO:     The sensor data database is connected.")
        self.assertEqual(formatter.format(record(logging.WARNING, "Offline")), "WARNING:  Offline")
        self.assertEqual(formatter.format(record(logging.CRITICAL, "Down")), "CRITICAL: Down")
        self.assertEqual(formatter.format(record(5, "Custom")), "Level 5:  Custom")

    def test_colours(self):
        """With colours only the level name is coloured, and the record is not changed."""
        formatter = LevelPrefixFormatter(use_colours=True)
        entry = record(logging.ERROR, "Failed")
        self.assertEqual(formatter.format(entry), "\033[31mERROR\033[0m:    Failed")
        self.assertFalse(hasattr(entry, "levelprefix"))
        self.assertEqual(formatter.format(record(5, "Custom")), "Level 5:  Custom")

    def test_colours_on_a_terminal(self):
        """By default the colours are used if stderr is a terminal."""
        for terminal in (True, False):
            with self.subTest(terminal=terminal), mock.patch("sys.stderr.isatty", return_value=terminal):
                self.assertEqual(LevelPrefixFormatter().use_colours, terminal)

    def test_exception(self):
        """The exception follows the message."""
        formatter = LevelPrefixFormatter(use_colours=False)
        error = ValueError("bad")
        entry = logging.LogRecord("x", logging.ERROR, __file__, 1, "Failed", None, (ValueError, error, None))
        self.assertEqual(formatter.format(entry), "ERROR:    Failed\nValueError: bad")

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
        self.assertEqual(stream.getvalue(), "WARNING:  The sensor data database is offline: refused\n")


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
        self.assertEqual(
            LevelPrefixFormatter(use_colours=False).format(rejected),
            "WARNING:  Invalid HTTP_HOST header: 'hal45:8000'. You may need to add 'hal45' to DJANGO_ALLOWED_HOSTS.",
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
