"""Tests of the version of the web interface, see core.version."""

from importlib.metadata import PackageNotFoundError
from unittest import mock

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
