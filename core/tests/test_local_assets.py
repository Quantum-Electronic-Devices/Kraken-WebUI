"""Tests of the asset download for local installations: management command, system check and template tag."""

import io
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.template import Context, Template
from django.test import SimpleTestCase, override_settings

from core import git_assets
from core.checks import check_git_assets
from core.templatetags.optional_static import optional_static

PYPROJECT = """
[tool.git_assets]
github_token_use_gh_cli_fallback = false

[tool.git_assets.sources.logo]
version_file = "version.txt"
target_dir = "static"
asset_name = "logo.svg"
repo = "example/logos"
"""


class _Response:
    """A minimal context-manager HTTP response."""

    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        """Return the payload."""
        return self._payload


class ProjectRootTestCase(SimpleTestCase):
    """Provide a temporary project root used as BASE_DIR."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "pyproject.toml").write_text(PYPROJECT.strip(), encoding="utf-8")
        (self.root / "version.txt").write_text("1.0.1\n", encoding="utf-8")
        settings_override = override_settings(BASE_DIR=self.root)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @property
    def target(self) -> Path:
        """The download target of the configured source."""
        return self.root / "static" / "logo.svg"


class SyncGitAssetsCommandTests(ProjectRootTestCase):
    """manage.py sync_git_assets downloads into the project root of the settings, whatever the working directory."""

    def call(self, *args: str) -> str:
        """Run the command and return its output."""
        output = io.StringIO()
        with patch("sys.stdout", output):
            call_command("sync_git_assets", *args, stdout=output)
        return output.getvalue()

    def test_download(self):
        """The asset is written to the static folder of the project."""
        with patch("core.git_assets.urlopen", return_value=_Response(b"<svg/>")) as urlopen:
            self.assertIn("Downloaded logo", self.call())
        self.assertEqual(self.target.read_bytes(), b"<svg/>")
        self.assertEqual(
            urlopen.call_args.args[0].full_url, "https://github.com/example/logos/releases/download/1.0.1/logo.svg"
        )

    def test_dry_run(self):
        """--dry-run only prints the download."""
        with patch("core.git_assets.urlopen") as urlopen:
            self.assertIn("logo: https://github.com/example/logos", self.call("--dry-run", "logo"))
        urlopen.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_missing_token(self):
        """A 404 without a token says that no token was found and how to provide one."""
        error = HTTPError("https://github.com/x", 404, "Not Found", {}, None)
        with patch("core.git_assets.urlopen", side_effect=error):
            with self.assertRaisesRegex(CommandError, r"HTTP 404\). No GitHub token was found.*GITHUB_TOKEN"):
                self.call()

    def test_token_is_not_reported_missing(self):
        """With a token, the error does not claim that it is missing."""
        error = HTTPError("https://api.github.com/x", 401, "Unauthorized", {}, None)
        with patch.dict(os.environ, {"GITHUB_TOKEN": "token"}):
            with patch("core.git_assets.urlopen", side_effect=error):
                with self.assertRaises(CommandError) as context:
                    self.call()
        self.assertIn("HTTP 401", str(context.exception))
        self.assertNotIn("No GitHub token", str(context.exception))

    def test_network_and_config_errors(self):
        """Network errors and unknown sources end the command with an error instead of a traceback."""
        with patch("core.git_assets.urlopen", side_effect=URLError("no network")):
            with self.assertRaisesRegex(CommandError, "no network"):
                self.call()
        with self.assertRaisesRegex(CommandError, "Unknown source 'nope'"):
            self.call("nope")


class GitAssetsCheckTests(ProjectRootTestCase):
    """The system check reports assets that were not downloaded."""

    def test_missing_assets(self):
        """A missing asset is reported with the command that downloads it."""
        messages = check_git_assets()
        self.assertEqual([message.id for message in messages], ["core.W001"])
        self.assertIn(str(self.target), messages[0].msg)
        self.assertIn("manage.py sync_git_assets", messages[0].hint)

    def test_downloaded_assets(self):
        """No warning once all assets are there."""
        self.target.parent.mkdir()
        self.target.write_bytes(b"<svg/>")
        self.assertEqual(check_git_assets(), [])
        self.assertEqual(git_assets.missing_targets(self.root), [])

    def test_without_config(self):
        """Without a pyproject.toml (or a broken one) there is nothing to check."""
        (self.root / "pyproject.toml").unlink()
        self.assertEqual(check_git_assets(), [])
        (self.root / "pyproject.toml").write_text("[tool]", encoding="utf-8")
        self.assertEqual(check_git_assets(), [])


class OptionalStaticTests(SimpleTestCase):
    """{% optional_static %} returns an empty URL for missing files instead of failing."""

    def test_existing_file(self):
        """Existing static files get their URL."""
        self.assertEqual(optional_static("css/kraken.css"), "/static/css/kraken.css")

    def test_missing_file(self):
        """Missing files give an empty string."""
        self.assertEqual(optional_static("does-not-exist.svg"), "")

    def test_file_missing_from_the_manifest(self):
        """A file that was not collected (manifest storage) gives an empty string."""
        with patch("core.templatetags.optional_static.static", side_effect=ValueError("Missing manifest entry")):
            self.assertEqual(optional_static("css/kraken.css"), "")

    def test_logo_fallback(self):
        """Without the downloaded logo, the header shows a text instead."""
        template = Template("{% include 'components/site_header.html' %}")
        with patch("core.templatetags.optional_static.finders.find", return_value=None):
            html = template.render(Context({}))
        self.assertIn('<span class="site-header__logo logo-text">QED</span>', html)
        self.assertNotIn("<img", html)
        with patch("core.templatetags.optional_static.finders.find", return_value="/static/logo_small_dark.svg"):
            html = template.render(Context({}))
        self.assertIn('<img class="site-header__logo" src="/static/logo_small_dark.svg"', html)
