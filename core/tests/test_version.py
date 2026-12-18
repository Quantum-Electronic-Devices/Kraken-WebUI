"""Tests of the version of the web interface, see core.version."""

from importlib.metadata import PackageNotFoundError
from unittest import mock

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from core import version
from core.version import app_version


class VersionTests(SimpleTestCase):
    """The version on the login page, in the API and in the banner."""

    def test_version(self):
        """The installed version is used, or "dev" in a source checkout."""
        with mock.patch.object(version, "version", return_value="1.2.3"):
            self.assertEqual(app_version(), "1.2.3")
        with mock.patch.object(version, "version", side_effect=PackageNotFoundError):
            self.assertEqual(app_version(), "dev")

    def test_pages_of_the_signed_out_user(self):
        """The pages of the signed-out user do not show the version: it would tell everybody which release runs."""
        pages = sorted(path.name for path in (settings.BASE_DIR / "templates" / "registration").glob("*.html"))
        self.assertIn("login.html", pages)
        with mock.patch.object(version, "version", return_value="1.2.3"):
            for page in pages:
                with self.subTest(page=page):
                    html = render_to_string(f"registration/{page}")
                    self.assertIn("<span>Kraken WebUI</span>", html)
                    self.assertNotIn("1.2.3", html)
