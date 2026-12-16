"""Tests of the banner at the start of the server, see core.banner."""

import platform
from unittest import mock

import django
from django.test import SimpleTestCase, override_settings

from core import banner
from core.banner import RULE, log_banner


class BannerTests(SimpleTestCase):
    """The banner names the versions, like the one of the sensor daemon."""

    @override_settings(DEBUG=False)
    def test_banner(self):
        """Three warnings: a rule, the versions, a rule."""
        with mock.patch.object(banner, "app_version", return_value="1.2.3"):
            with self.assertLogs("core.banner", "WARNING") as logs:
                log_banner()
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                RULE,
                f"Starting Kraken-WebUI v1.2.3 (Python {platform.python_version()}, Django {django.get_version()})...",
                RULE,
            ],
        )

    @override_settings(DEBUG=True)
    def test_debug(self):
        """In debug mode a warning follows."""
        with self.assertLogs("core.banner", "WARNING") as logs:
            log_banner()
        self.assertEqual(logs.records[-1].getMessage(), "Debug mode is on. Never use it in production (DJANGO_DEBUG).")
