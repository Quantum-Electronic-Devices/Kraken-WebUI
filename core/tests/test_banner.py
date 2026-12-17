"""Tests of the banner at the start of the server, see core.banner."""

import platform
from unittest import mock

import django
from django.test import SimpleTestCase, override_settings

from core import banner
from core.banner import RULE, host_names, listen_address, log_banner


class BannerTests(SimpleTestCase):
    """The banner names the versions, like the one of the sensor daemon."""

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["kraken.example.com", "localhost"])
    def test_banner(self):
        """Four warnings: a rule, the versions, the address and the host names, a rule."""
        with (
            mock.patch.object(banner, "app_version", return_value="1.2.3"),
            mock.patch.object(banner, "listen_address", return_value="http://0.0.0.0:8000"),
            self.assertLogs("core.banner", "WARNING") as logs,
        ):
            log_banner()
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                RULE,
                f"Starting Kraken-WebUI v1.2.3 (Python {platform.python_version()}, Django {django.get_version()})...",
                "Listening on http://0.0.0.0:8000 for host names: kraken.example.com, localhost",
                RULE,
            ],
        )

    def test_listen_address(self):
        """The options of uvicorn win over its environment variables, which win over its defaults."""
        self.assertEqual(listen_address([], {}), "http://127.0.0.1:8000")
        self.assertEqual(listen_address([], {"UVICORN_HOST": "0.0.0.0", "UVICORN_PORT": "8080"}), "http://0.0.0.0:8080")
        environ = {"UVICORN_HOST": "0.0.0.0", "UVICORN_PORT": "8080"}
        argv = ["uvicorn", "config.asgi:application", "--host", "::", "--port=9000"]
        self.assertEqual(listen_address(argv, environ), "http://[::]:9000")
        # An option without a value is ignored
        self.assertEqual(listen_address(["uvicorn", "--port"], {}), "http://127.0.0.1:8000")
        # The command line and the environment of the process
        with mock.patch.object(banner.sys, "argv", ["uvicorn"]), mock.patch.dict(banner.os.environ, environ):
            self.assertEqual(listen_address(), "http://0.0.0.0:8080")

    def test_host_names(self):
        """The allowed host names, a wildcard, or none."""
        with override_settings(ALLOWED_HOSTS=["kraken.example.com", ""]):
            self.assertEqual(host_names(), "host names: kraken.example.com")
        with override_settings(ALLOWED_HOSTS=["localhost", "*"]):
            self.assertEqual(host_names(), "any host name")
        with override_settings(ALLOWED_HOSTS=[]):
            self.assertEqual(host_names(), "no host name (DJANGO_ALLOWED_HOSTS is empty)")

    @override_settings(DEBUG=True, DEBUG_SOURCE=".env")
    def test_debug(self):
        """In debug mode a warning follows, which tells where DJANGO_DEBUG is set."""
        with self.assertLogs("core.banner", "WARNING") as logs:
            log_banner()
        self.assertEqual(
            logs.records[-1].getMessage(),
            "Debug mode is on: DJANGO_DEBUG is set in .env. Never use it in production.",
        )
