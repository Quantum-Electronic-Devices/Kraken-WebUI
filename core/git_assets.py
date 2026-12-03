"""Sync artifacts from GitHub releases based on pyproject config."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_USER_AGENT = "kraken-webui ci"
DEFAULT_GITHUB_TOKEN_ENV = "GITHUB_TOKEN"
# Versions end up in request URLs, so only accept plain tag-like values.
VERSION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


def _origin(url: str) -> tuple[str, str, int | None]:
    """Return the (scheme, host, port) origin of a URL."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    default_port = {"https": 443, "http": 80}.get(scheme)
    return scheme, (parsed.hostname or "").lower(), parsed.port or default_port


class _CredentialSafeRedirectHandler(HTTPRedirectHandler):
    """
    Follow redirects without handing the GitHub token to another origin.

    urllib copies every request header, including ``Authorization``, to the redirect target. GitHub answers asset
    downloads with a redirect to a pre-signed URL on a storage host, which would otherwise receive the token.
    """

    def redirect_request(
        self, req, fp, code, msg, headers, newurl
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        if urlparse(newurl).scheme.lower() != "https":
            raise HTTPError(newurl, code, f"Refusing to follow redirect to non-HTTPS URL {newurl!r}.", headers, fp)

        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and _origin(newurl) != _origin(req.full_url):
            redirected.remove_header("Authorization")
        return redirected


# Module-level so tests can replace it, like the ``urllib.request.urlopen`` it stands in for.
urlopen = build_opener(_CredentialSafeRedirectHandler).open


@dataclass(frozen=True)
class GitAssetSource:  # pylint: disable=too-many-instance-attributes
    """Config for one GitHub-backed asset source."""

    name: str
    version_file: Path
    target_dir: Path
    asset_name: str
    output_name: str
    repo: str | None
    release_tag_template: str
    download_url_template: str | None

    def build_download_url(self, version: str) -> str:
        """Build the final download URL for a specific version."""
        tag = self.release_tag_template.format(version=version)
        if self.download_url_template is not None:
            return self.download_url_template.format(
                version=version,
                tag=tag,
                asset_name=self.asset_name,
                output_name=self.output_name,
                repo=self.repo or "",
            )
        if self.repo is None:
            raise ValueError(f"Source {self.name!r} is missing both repo and download_url_template.")
        return f"https://github.com/{self.repo}/releases/download/{tag}/{self.asset_name}"

    @property
    def target_path(self) -> Path:
        """Final local output path."""
        return self.target_dir / self.output_name


@dataclass(frozen=True)
class GitAssetsConfig:
    """Runtime options shared by all asset sources."""

    user_agent: str
    github_token_use_gh_cli_fallback: bool
    github_token: str | None


def _resolve_root(root: str | Path | None = None) -> Path:
    """Resolve the project root from an explicit value or the caller's cwd."""
    if root is None:
        return Path.cwd().resolve()
    return Path(root).resolve()


def _read_pyproject(root: Path) -> dict:
    pyproject_file = root / "pyproject.toml"
    return tomllib.loads(pyproject_file.read_text(encoding="utf-8"))


def _build_source(source_name: str, raw_source: dict, root: Path) -> GitAssetSource:
    """Build one source config from its raw pyproject table."""
    required_keys = {"version_file", "target_dir", "asset_name"}
    missing_keys = [key for key in required_keys if key not in raw_source]
    if missing_keys:
        missing = ", ".join(sorted(missing_keys))
        raise ValueError(f"Source {source_name!r} is missing required keys: {missing}.")

    repo = raw_source.get("repo")
    download_url_template = raw_source.get("download_url_template")
    if repo is not None and not isinstance(repo, str):
        raise ValueError(f"Source {source_name!r} key repo must be a string.")
    if download_url_template is not None and not isinstance(download_url_template, str):
        raise ValueError(f"Source {source_name!r} key download_url_template must be a string.")
    if repo is None and download_url_template is None:
        raise ValueError(f"Source {source_name!r} needs either repo or download_url_template.")

    asset_name = str(raw_source["asset_name"])
    return GitAssetSource(
        name=source_name,
        version_file=root / str(raw_source["version_file"]),
        target_dir=root / str(raw_source["target_dir"]),
        asset_name=asset_name,
        output_name=str(raw_source.get("output_name", asset_name)),
        repo=repo,
        release_tag_template=str(raw_source.get("release_tag_template", "{version}")),
        download_url_template=download_url_template,
    )


def _read_sources(root: str | Path | None = None) -> tuple[GitAssetsConfig, dict[str, GitAssetSource]]:
    resolved_root = _resolve_root(root)
    data = _read_pyproject(resolved_root)
    config = data.get("tool", {}).get("git_assets")
    if not isinstance(config, dict):
        raise ValueError("Missing [tool.git_assets] in pyproject.toml.")

    user_agent = config.get("user_agent", DEFAULT_USER_AGENT)
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise ValueError("tool.git_assets.user_agent must be a non-empty string.")

    github_token_use_gh_cli_fallback = config.get("github_token_use_gh_cli_fallback", True)
    if not isinstance(github_token_use_gh_cli_fallback, bool):
        raise ValueError("tool.git_assets.github_token_use_gh_cli_fallback must be a boolean.")

    token_value = os.getenv(DEFAULT_GITHUB_TOKEN_ENV, "").strip()
    github_token = token_value or None

    raw_sources = config.get("sources")
    if not isinstance(raw_sources, dict) or not raw_sources:
        raise ValueError("tool.git_assets.sources must define at least one source.")

    sources: dict[str, GitAssetSource] = {}
    for source_name, raw_source in raw_sources.items():
        if not isinstance(raw_source, dict):
            raise ValueError(f"Source {source_name!r} must be a table in pyproject.toml.")
        sources[source_name] = _build_source(source_name, raw_source, resolved_root)

    return (
        GitAssetsConfig(
            user_agent=user_agent.strip(),
            github_token_use_gh_cli_fallback=github_token_use_gh_cli_fallback,
            github_token=github_token,
        ),
        sources,
    )


def _read_version(source: GitAssetSource) -> str:
    version = source.version_file.read_text(encoding="utf-8").strip()
    if not version:
        raise ValueError(f"Version file is empty: {source.version_file}")
    if VERSION_PATTERN.fullmatch(version) is None:
        raise ValueError(f"Version file contains an invalid version {version!r}: {source.version_file}")
    return version


def _read_github_token_from_gh_cli() -> str | None:
    """Read an auth token from the local GitHub CLI session."""
    if which("gh") is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = result.stdout.strip()
    return token or None


def _resolve_github_token(config: GitAssetsConfig) -> GitAssetsConfig:
    """Return config with a best-effort resolved GitHub token."""
    if config.github_token is not None:
        return config
    if not config.github_token_use_gh_cli_fallback:
        return config
    gh_token = _read_github_token_from_gh_cli()
    if gh_token is None:
        return config
    return GitAssetsConfig(
        user_agent=config.user_agent,
        github_token_use_gh_cli_fallback=config.github_token_use_gh_cli_fallback,
        github_token=gh_token,
    )


def _is_github_url(url: str) -> bool:
    """Return True when a URL points to a GitHub-controlled host."""
    host = (urlparse(url).hostname or "").lower()
    return host in {"github.com", "api.github.com", "uploads.github.com"}


def _build_headers(
    config: GitAssetsConfig,
    *,
    accept: str | None = None,
    include_auth: bool = False,
) -> dict[str, str]:
    """Build HTTP headers for asset requests."""
    headers = {"User-Agent": config.user_agent}
    if include_auth and config.github_token:
        headers["Authorization"] = f"Bearer {config.github_token}"
    if accept is not None:
        headers["Accept"] = accept
    return headers


def _download_bytes(url: str, headers: dict[str, str]) -> bytes:
    """Download raw bytes from the given HTTPS URL."""
    if urlparse(url).scheme.lower() != "https":
        raise ValueError(f"Refusing to download from non-HTTPS URL {url!r}.")
    request = Request(url, headers=headers)
    with urlopen(request, timeout=30) as response:
        return response.read()


def _download_repo_asset(source: GitAssetSource, version: str, config: GitAssetsConfig) -> bytes:
    """Download one release asset via the GitHub API."""
    if source.repo is None:
        raise ValueError(f"Source {source.name!r} has no repo configured.")

    tag = source.release_tag_template.format(version=version)
    release_url = f"https://api.github.com/repos/{source.repo}/releases/tags/{tag}"
    release_headers = _build_headers(config, accept="application/vnd.github+json", include_auth=True)
    release_headers["X-GitHub-Api-Version"] = "2022-11-28"
    release_data = json.loads(_download_bytes(release_url, release_headers).decode("utf-8"))

    assets = release_data.get("assets")
    if not isinstance(assets, list):
        raise ValueError(f"Release {tag!r} for {source.repo} does not include a valid asset list.")

    asset = next(
        (item for item in assets if isinstance(item, dict) and str(item.get("name", "")) == source.asset_name),
        None,
    )
    if asset is None:
        available_assets = ", ".join(
            sorted(str(item.get("name")) for item in assets if isinstance(item, dict) and item.get("name"))
        )
        raise ValueError(
            f"Asset {source.asset_name!r} not found in release {tag!r} for {source.repo}. "
            f"Available: {available_assets or 'none'}."
        )

    asset_url = asset.get("url")
    if not isinstance(asset_url, str) or not asset_url:
        raise ValueError(
            f"Asset metadata for {source.asset_name!r} in release {tag!r} for {source.repo} is missing a download URL."
        )

    # The URL comes from the API response: only send the token back to GitHub.
    asset_headers = _build_headers(config, accept="application/octet-stream", include_auth=_is_github_url(asset_url))
    asset_headers["X-GitHub-Api-Version"] = "2022-11-28"
    return _download_bytes(asset_url, asset_headers)


def sync_source(source_name: str, *, dry_run: bool = False, root: str | Path | None = None) -> Path:
    """Sync one named source."""
    config, sources = _read_sources(root)
    try:
        source = sources[source_name]
    except KeyError as error:
        available = ", ".join(sorted(sources))
        raise ValueError(f"Unknown source {source_name!r}. Available: {available}") from error

    version = _read_version(source)
    download_url = source.build_download_url(version)
    target_path = source.target_path

    if dry_run:
        print(f"{source.name}: {download_url} -> {target_path}")
        return target_path

    config = _resolve_github_token(config)
    source.target_dir.mkdir(parents=True, exist_ok=True)
    try:
        if config.github_token and source.repo is not None and source.download_url_template is None:
            payload = _download_repo_asset(source, version, config)
        else:
            payload = _download_bytes(download_url, _build_headers(config, include_auth=_is_github_url(download_url)))
    except HTTPError as error:
        hint = ""
        if source.repo is not None:
            hint = (
                f" Ensure environment variable {DEFAULT_GITHUB_TOKEN_ENV!r} contains a token "
                f"with read access to {source.repo}, or authenticate via `gh auth login`."
            )
            if config.github_token is None:
                # A private repository answers anonymous requests with 404, which looks like a wrong version.
                hint = f" No GitHub token was found, but {source.repo} may be private.{hint}"
        raise RuntimeError(
            f"Failed to download {source.name!r} from {download_url} (HTTP {error.code}).{hint}"
        ) from error

    target_path.write_bytes(payload)
    print(f"Downloaded {source.name} -> {target_path}")
    return target_path


def sync_sources(
    source_names: list[str] | None = None,
    *,
    dry_run: bool = False,
    root: str | Path | None = None,
) -> list[Path]:
    """Sync selected sources, or all when no source names are supplied."""
    _, sources = _read_sources(root)
    names = source_names if source_names else sorted(sources)
    return [sync_source(name, dry_run=dry_run, root=root) for name in names]


def missing_targets(root: str | Path | None = None) -> list[Path]:
    """Return the target paths of the configured sources that have not been downloaded yet."""
    _, sources = _read_sources(root)
    return sorted(source.target_path for source in sources.values() if not source.target_path.is_file())


def _build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Sync configured assets from GitHub releases.")
    parser.add_argument(
        "sources",
        nargs="*",
        help="Optional source names to sync. If omitted, all configured sources are synced.",
    )
    parser.add_argument(
        "--root",
        help="Project root containing pyproject.toml. Defaults to the caller's current working directory.",
    )
    parser.add_argument("--list", action="store_true", help="List configured sources and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Print download actions without downloading.")
    return parser


def main() -> None:
    """Run the command-line interface for syncing configured assets."""
    parser = _build_argument_parser()
    args = parser.parse_args()
    _, sources = _read_sources(args.root)

    if args.list:
        for name in sorted(sources):
            source = sources[name]
            print(f"{name}: version={source.version_file} target={source.target_path}")
        return

    if args.sources:
        unknown = sorted(set(args.sources) - set(sources))
        if unknown:
            parser.error(f"Unknown source(s): {', '.join(unknown)}")

    sync_sources(args.sources, dry_run=args.dry_run, root=args.root)


if __name__ == "__main__":
    main()
