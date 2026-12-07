"""Tests for git asset path resolution."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from core import git_assets


class _MockHttpResponse:
    """Minimal context-manager wrapper for mocked HTTP responses."""

    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        """Return the mocked response payload."""
        return self._payload


class GitAssetsScriptTests(SimpleTestCase):
    """Verify git asset config roots are resolved from the expected location."""

    def setUp(self) -> None:
        # The script reports its downloads on stdout; they do not belong in the test output.
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def assert_paths_equal(self, actual: Path, expected: Path) -> None:
        """Compare paths after normalizing Windows path aliases."""
        self.assertEqual(actual.resolve(), expected.resolve())

    def test_read_sources_uses_explicit_root_argument(self):
        """Passing a root should resolve config relative to that directory."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
repo = "example/repo"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")

            target_path = git_assets.sync_source("demo", dry_run=True, root=root)

            self.assert_paths_equal(target_path, root / "assets" / "demo.zip")

    def test_read_sources_defaults_to_current_working_directory(self):
        """Without a root argument, the caller's cwd should be treated as the root."""
        original_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
repo = "example/repo"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")

            try:
                os.chdir(root)
                target_path = git_assets.sync_source("demo", dry_run=True)
            finally:
                os.chdir(original_cwd)

            self.assert_paths_equal(target_path, root / "assets" / "demo.zip")

    def test_sync_source_adds_authorization_header_when_token_is_configured(self):
        """Token-configured GitHub sources should send an Authorization header."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
download_url_template = "https://github.com/example/repo/releases/download/{version}/{asset_name}"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            captured = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                captured["request"] = request
                return _MockHttpResponse(b"demo-payload")

            with patch.dict(os.environ, {"GITHUB_TOKEN": "  private-token  "}, clear=False):
                with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                    output_path = git_assets.sync_source("demo", root=root)

            self.assert_paths_equal(output_path, root / "assets" / "demo.zip")
            self.assertEqual(output_path.read_bytes(), b"demo-payload")
            request_headers = {key.lower(): value for key, value in captured["request"].header_items()}
            self.assertEqual(request_headers.get("authorization"), "Bearer private-token")
            self.assertEqual(request_headers.get("user-agent"), git_assets.DEFAULT_USER_AGENT)

    def test_sync_source_does_not_leak_token_to_non_github_download_url(self):
        """Token auth should not be attached to non-GitHub download hosts."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
download_url_template = "https://example.com/releases/{asset_name}"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            captured = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                captured["request"] = request
                return _MockHttpResponse(b"demo-payload")

            with patch.dict(os.environ, {"GITHUB_TOKEN": "private-token"}, clear=False):
                with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                    git_assets.sync_source("demo", root=root)

            request_headers = {key.lower(): value for key, value in captured["request"].header_items()}
            self.assertNotIn("authorization", request_headers)

    def test_sync_source_omits_authorization_header_without_token(self):
        """Sources should keep working without a token for public URLs."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]
github_token_use_gh_cli_fallback = false

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
download_url_template = "https://example.com/releases/{asset_name}"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            captured = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                captured["request"] = request
                return _MockHttpResponse(b"demo-payload")

            with patch.dict(os.environ, {}, clear=True):
                with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                    git_assets.sync_source("demo", root=root)

            request_headers = {key.lower(): value for key, value in captured["request"].header_items()}
            self.assertNotIn("authorization", request_headers)

    def test_sync_source_uses_gh_cli_fallback_token(self):
        """If env token is missing, gh auth token should be used when available."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
download_url_template = "https://github.com/example/repo/releases/download/{version}/{asset_name}"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            captured = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                captured["request"] = request
                return _MockHttpResponse(b"demo-payload")

            with patch.dict(os.environ, {}, clear=True):
                with patch("core.git_assets.which", return_value="/usr/bin/gh"):
                    with patch(
                        "core.git_assets.subprocess.run",
                        return_value=subprocess.CompletedProcess(
                            args=["gh", "auth", "token"],
                            returncode=0,
                            stdout="gh-token\n",
                            stderr="",
                        ),
                    ) as mock_subprocess_run:
                        with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                            git_assets.sync_source("demo", root=root)

            request_headers = {key.lower(): value for key, value in captured["request"].header_items()}
            self.assertEqual(request_headers.get("authorization"), "Bearer gh-token")
            mock_subprocess_run.assert_called_once_with(
                ["gh", "auth", "token"],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )

    def test_sync_source_prefers_env_token_over_gh_cli_fallback(self):
        """Env token should win over gh CLI fallback when both are possible."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
download_url_template = "https://github.com/example/repo/releases/download/{version}/{asset_name}"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            captured = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                captured["request"] = request
                return _MockHttpResponse(b"demo-payload")

            with patch.dict(os.environ, {"GITHUB_TOKEN": "env-token"}, clear=False):
                with patch("core.git_assets.which", return_value="/usr/bin/gh"):
                    with patch("core.git_assets.subprocess.run") as mock_subprocess_run:
                        with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                            git_assets.sync_source("demo", root=root)

            request_headers = {key.lower(): value for key, value in captured["request"].header_items()}
            self.assertEqual(request_headers.get("authorization"), "Bearer env-token")
            mock_subprocess_run.assert_not_called()

    def test_sync_source_uses_github_api_for_repo_sources_with_token(self):
        """Repo-based sources should use the GitHub API flow when a token is set."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]
user_agent = "ci-test-agent"

[tool.git_assets.sources.demo]
repo = "example/private-repo"
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            requests = []
            release_payload = json.dumps(
                {
                    "assets": [
                        {
                            "name": "demo.zip",
                            "url": "https://api.github.com/repos/example/private-repo/releases/assets/42",
                        }
                    ]
                }
            ).encode("utf-8")

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                requests.append(request)
                if len(requests) == 1:
                    return _MockHttpResponse(release_payload)
                if len(requests) == 2:
                    return _MockHttpResponse(b"private-asset")
                raise AssertionError("Unexpected number of requests.")

            with patch.dict(os.environ, {"GITHUB_TOKEN": "private-token"}, clear=False):
                with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                    output_path = git_assets.sync_source("demo", root=root)

            self.assertEqual(output_path.read_bytes(), b"private-asset")
            self.assertEqual(len(requests), 2)
            self.assertEqual(
                requests[0].full_url,
                "https://api.github.com/repos/example/private-repo/releases/tags/1.2.3",
            )
            self.assertEqual(
                requests[1].full_url,
                "https://api.github.com/repos/example/private-repo/releases/assets/42",
            )
            first_headers = {key.lower(): value for key, value in requests[0].header_items()}
            second_headers = {key.lower(): value for key, value in requests[1].header_items()}
            self.assertEqual(first_headers.get("authorization"), "Bearer private-token")
            self.assertEqual(second_headers.get("authorization"), "Bearer private-token")
            self.assertEqual(first_headers.get("accept"), "application/vnd.github+json")
            self.assertEqual(second_headers.get("accept"), "application/octet-stream")

    def test_redirect_to_other_origin_drops_authorization_header(self):
        """The token must not follow GitHub's redirect to the asset storage host."""
        handler = git_assets._CredentialSafeRedirectHandler()  # pylint: disable=protected-access
        request = git_assets.Request(
            "https://api.github.com/repos/example/private-repo/releases/assets/42",
            headers={"Authorization": "Bearer secret-token", "User-Agent": "demo-agent"},
        )

        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://release-assets.githubusercontent.com/demo.zip?sig=abc"
        )

        self.assertIsNotNone(redirected)
        self.assertIsNone(redirected.get_header("Authorization"))
        self.assertEqual(redirected.get_header("User-agent"), "demo-agent")

    def test_redirect_to_same_origin_keeps_authorization_header(self):
        """Redirects that stay on the same origin still need the token."""
        handler = git_assets._CredentialSafeRedirectHandler()  # pylint: disable=protected-access
        request = git_assets.Request(
            "https://api.github.com/repos/example/old-name/releases/tags/1.2.3",
            headers={"Authorization": "Bearer secret-token"},
        )

        redirected = handler.redirect_request(
            request, None, 301, "Moved Permanently", {}, "https://api.github.com/repositories/1/releases/tags/1.2.3"
        )

        self.assertEqual(redirected.get_header("Authorization"), "Bearer secret-token")

    def test_redirect_to_plain_http_is_refused(self):
        """A redirect must not downgrade the download to an unencrypted connection."""
        handler = git_assets._CredentialSafeRedirectHandler()  # pylint: disable=protected-access
        request = git_assets.Request("https://github.com/example/repo/releases/download/1.2.3/demo.zip")

        with self.assertRaises(git_assets.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://example.com/demo.zip")

    def test_download_refuses_non_https_urls(self):
        """Only HTTPS downloads are allowed, which also rules out file:// and ftp:// URLs."""
        for url in ("http://example.com/demo.zip", "file:///etc/passwd"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    git_assets._download_bytes(url, {})  # pylint: disable=protected-access

    def test_sync_source_rejects_malformed_version(self):
        """Version files feed request URLs, so path or query tricks must be rejected."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
repo = "example/repo"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("../../other/repo?x=1", encoding="utf-8")

            with self.assertRaises(ValueError):
                git_assets.sync_source("demo", dry_run=True, root=root)

    def test_api_asset_url_on_foreign_host_does_not_receive_token(self):
        """An asset URL outside GitHub in the API response must be fetched without the token."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "pyproject.toml").write_text(
                """
[tool.git_assets]
github_token_use_gh_cli_fallback = false

[tool.git_assets.sources.demo]
version_file = "versions/demo.txt"
target_dir = "assets"
asset_name = "demo.zip"
repo = "example/private-repo"
""".strip(),
                encoding="utf-8",
            )
            (root / "versions").mkdir()
            (root / "versions" / "demo.txt").write_text("1.2.3", encoding="utf-8")
            release = {"assets": [{"name": "demo.zip", "url": "https://evil.example/assets/42"}]}
            seen: dict[str, str | None] = {}

            def fake_urlopen(request, timeout):  # pylint: disable=unused-argument
                seen[request.full_url] = request.get_header("Authorization")
                if request.full_url.startswith("https://api.github.com/"):
                    return _MockHttpResponse(json.dumps(release).encode("utf-8"))
                return _MockHttpResponse(b"payload")

            with patch.dict(os.environ, {"GITHUB_TOKEN": "secret-token"}, clear=False):
                with patch("core.git_assets.urlopen", side_effect=fake_urlopen):
                    git_assets.sync_source("demo", root=root)

            self.assertIsNone(seen["https://evil.example/assets/42"])
