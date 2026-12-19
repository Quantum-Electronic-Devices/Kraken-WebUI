"""Tests of the error handling and the command line of the git asset sync (core.git_assets)."""

import io
import json
import os
import subprocess
import tempfile
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import SimpleTestCase

from core import git_assets

BASE_CONFIG = """
[tool.git_assets]
github_token_use_gh_cli_fallback = false

[tool.git_assets.sources.demo]
version_file = "version.txt"
target_dir = "assets"
asset_name = "demo.svg"
repo = "example/repo"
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


class GitAssetsTestCase(SimpleTestCase):
    """Provide a temporary project root."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.write(BASE_CONFIG)
        (self.root / "version.txt").write_text("1.0.1\n", encoding="utf-8")

    def write(self, pyproject: str) -> None:
        """Write the pyproject.toml of the temporary root."""
        (self.root / "pyproject.toml").write_text(pyproject.strip(), encoding="utf-8")


class ConfigValidationTests(GitAssetsTestCase):
    """Invalid configurations are rejected with a clear message."""

    def assert_config_error(self, pyproject: str, message: str) -> None:
        """Reading the sources fails with the given message."""
        self.write(pyproject)
        with self.assertRaisesRegex(ValueError, message):
            git_assets.sync_source("demo", dry_run=True, root=self.root)

    def test_missing_section(self):
        """[tool.git_assets] is required."""
        self.assert_config_error("[tool.other]\n", "Missing \\[tool.git_assets\\]")

    def test_invalid_user_agent(self):
        """The user agent must be a non-empty string."""
        self.assert_config_error('[tool.git_assets]\nuser_agent = " "\n', "user_agent")

    def test_invalid_gh_fallback(self):
        """The gh fallback switch must be a boolean."""
        self.assert_config_error('[tool.git_assets]\ngithub_token_use_gh_cli_fallback = "yes"\n', "boolean")

    def test_no_sources(self):
        """At least one source is required."""
        self.assert_config_error("[tool.git_assets]\n", "at least one source")

    def test_source_not_a_table(self):
        """Each source must be a table."""
        self.assert_config_error('[tool.git_assets.sources]\ndemo = "x"\n', "must be a table")

    def test_missing_keys(self):
        """Required keys are listed."""
        self.assert_config_error(
            '[tool.git_assets.sources.demo]\nrepo = "a/b"\n', "asset_name, target_dir, version_file"
        )

    def test_wrong_types(self):
        """repo and download_url_template must be strings, and one of them is needed."""
        keys = 'version_file = "v"\ntarget_dir = "t"\nasset_name = "a"\n'
        self.assert_config_error(f"[tool.git_assets.sources.demo]\n{keys}repo = 1\n", "repo must be a string")
        self.assert_config_error(
            f"[tool.git_assets.sources.demo]\n{keys}download_url_template = 1\n", "download_url_template must be"
        )
        self.assert_config_error(f"[tool.git_assets.sources.demo]\n{keys}", "needs either repo")

    def test_empty_version(self):
        """An empty version file is an error."""
        (self.root / "version.txt").write_text("\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty"):
            git_assets.sync_source("demo", dry_run=True, root=self.root)

    def test_unknown_source(self):
        """Unknown source names list the available ones."""
        with self.assertRaisesRegex(ValueError, "Available: demo"):
            git_assets.sync_source("nope", dry_run=True, root=self.root)

    def test_source_without_repo_or_template(self):
        """A source built without repo and template cannot build a download URL or use the API."""
        source = git_assets.GitAssetSource(
            name="x",
            version_file=Path("v"),
            target_dir=Path("t"),
            asset_name="a",
            output_name="a",
            repo=None,
            release_tag_template="{version}",
            download_url_template=None,
        )
        with self.assertRaisesRegex(ValueError, "missing both"):
            source.build_download_url("1")
        config = git_assets.GitAssetsConfig(user_agent="u", github_token_use_gh_cli_fallback=False, github_token="t")
        with self.assertRaisesRegex(ValueError, "no repo"):
            git_assets._download_repo_asset(source, "1", config)  # pylint: disable=protected-access


class GhCliTests(SimpleTestCase):
    """The token fallback via the GitHub CLI."""

    def test_no_gh_cli(self):
        """Without gh no token is found."""
        with patch("core.git_assets.which", return_value=None):
            self.assertIsNone(git_assets._read_github_token_from_gh_cli())  # pylint: disable=protected-access

    def test_gh_cli_fails(self):
        """A failing gh call yields no token."""
        with patch("core.git_assets.which", return_value="/usr/bin/gh"):
            with patch("core.git_assets.subprocess.run", side_effect=subprocess.TimeoutExpired("gh", 5)):
                self.assertIsNone(git_assets._read_github_token_from_gh_cli())  # pylint: disable=protected-access

    def test_gh_cli_without_token(self):
        """gh without a login leaves the configuration without token."""
        config = git_assets.GitAssetsConfig(user_agent="u", github_token_use_gh_cli_fallback=True, github_token=None)
        with patch("core.git_assets._read_github_token_from_gh_cli", return_value=None):
            self.assertIs(git_assets._resolve_github_token(config), config)  # pylint: disable=protected-access


class ReleaseApiTests(GitAssetsTestCase):
    """Malformed GitHub release responses and HTTP errors."""

    def sync_with_release(self, release):
        """Sync the demo source with a token, answering the release API with `release`."""
        payload = json.dumps(release).encode("utf-8")
        with patch.dict(os.environ, {"GITHUB_TOKEN": "token"}):
            with patch("core.git_assets.urlopen", return_value=_Response(payload)):
                return git_assets.sync_source("demo", root=self.root)

    def test_no_asset_list(self):
        """The release must contain an asset list."""
        with self.assertRaisesRegex(ValueError, "valid asset list"):
            self.sync_with_release({"assets": None})

    def test_asset_not_found(self):
        """A missing asset lists the available ones, or none."""
        with self.assertRaisesRegex(ValueError, "Available: logo.svg"):
            self.sync_with_release({"assets": [{"name": "logo.svg"}, "garbage", {"id": 1}]})
        with self.assertRaisesRegex(ValueError, "Available: none"):
            self.sync_with_release({"assets": []})
        # In natural order: numbers by their value, case-insensitively, ties by the name
        assets = [{"name": name} for name in ("logo-10.svg", "logo-2.svg", "Logo-2.svg", "logo-1.svg")]
        with self.assertRaisesRegex(ValueError, "Available: logo-1.svg, Logo-2.svg, logo-2.svg, logo-10.svg[.]$"):
            self.sync_with_release({"assets": assets})

    def test_asset_without_url(self):
        """The asset metadata must carry a download URL."""
        with self.assertRaisesRegex(ValueError, "missing a download URL"):
            self.sync_with_release({"assets": [{"name": "demo.svg", "url": ""}]})

    def test_http_error_with_hint(self):
        """HTTP errors of repo sources explain how to provide a token."""
        error = HTTPError("https://github.com/x", 404, "Not Found", Message(), None)
        with patch.dict(os.environ, {}, clear=True):
            with patch("core.git_assets.urlopen", side_effect=error):
                with self.assertRaisesRegex(RuntimeError, "HTTP 404.*GITHUB_TOKEN"):
                    git_assets.sync_source("demo", root=self.root)

    def test_http_error_without_repo(self):
        """Template-only sources get no token hint."""
        self.write("""
[tool.git_assets]
github_token_use_gh_cli_fallback = false

[tool.git_assets.sources.demo]
version_file = "version.txt"
target_dir = "assets"
asset_name = "demo.svg"
download_url_template = "https://example.com/{version}/{asset_name}"
""")
        error = HTTPError("https://example.com/x", 500, "Server Error", Message(), None)
        with patch("core.git_assets.urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as context:
                git_assets.sync_source("demo", root=self.root)
        self.assertNotIn("GITHUB_TOKEN", str(context.exception))


class CommandLineTests(GitAssetsTestCase):
    """sync_sources() and the sync-git-assets command."""

    def run_main(self, *args: str) -> str:
        """Run the command line and return its output."""
        output = io.StringIO()
        with patch("sys.argv", ["sync-git-assets", "--root", str(self.root), *args]):
            with redirect_stdout(output):
                git_assets.main()
        return output.getvalue()

    def test_sync_sources(self):
        """All sources are synced when none are named."""
        with redirect_stdout(io.StringIO()):
            self.assertEqual(len(git_assets.sync_sources(dry_run=True, root=self.root)), 1)
            self.assertEqual(len(git_assets.sync_sources(["demo"], dry_run=True, root=self.root)), 1)

    def test_list(self):
        """--list prints the configured sources."""
        self.assertIn("demo: version=", self.run_main("--list"))

    def test_dry_run(self):
        """--dry-run prints the download URL."""
        output = self.run_main("--dry-run", "demo")
        self.assertIn("https://github.com/example/repo/releases/download/1.0.1/demo.svg", output)
        self.assertIn("https://github.com/example/repo/releases/download/1.0.1/demo.svg", self.run_main("--dry-run"))

    def test_unknown_source(self):
        """Unknown sources exit with a usage error."""
        with patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                self.run_main("nope")

    def test_natural_order(self):
        """The sources are listed, synced and named in errors in natural order, ties by the name."""
        names = ("demo10", "demo2", "Demo2", "demo1")
        self.write(
            "[tool.git_assets]\ngithub_token_use_gh_cli_fallback = false\n"
            + "".join(
                f'[tool.git_assets.sources.{name}]\nversion_file = "version.txt"\ntarget_dir = "assets"\n'
                f'asset_name = "{name}.svg"\nrepo = "example/repo"\n'
                for name in names
            )
        )
        in_order = ["demo1", "Demo2", "demo2", "demo10"]
        listed = self.run_main("--list").splitlines()
        self.assertEqual([line.split(":")[0] for line in listed], in_order)
        with redirect_stdout(io.StringIO()):
            paths = git_assets.sync_sources(dry_run=True, root=self.root)
        self.assertEqual([path.stem for path in paths], in_order)
        with self.assertRaisesRegex(ValueError, "Available: demo1, Demo2, demo2, demo10$"):
            git_assets.sync_source("nope", dry_run=True, root=self.root)
        stderr = io.StringIO()
        with patch("sys.stderr", stderr):
            with self.assertRaises(SystemExit):
                self.run_main("x10", "X2", "x2", "x1")
        self.assertIn("Unknown source(s): x1, X2, x2, x10", stderr.getvalue())
