"""Tests for configured git assets that should exist locally."""

import tomllib
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, tag


@tag("build-only")
class GitAssetPresenceTests(SimpleTestCase):
    """Verify configured git assets are present locally."""

    def test_all_configured_git_assets_exist(self):
        """Each configured git asset should already exist at its target path."""
        pyproject_path = Path(settings.BASE_DIR) / "pyproject.toml"
        pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        sources = pyproject_data["tool"]["git_assets"]["sources"]

        for source_name, source_config in sorted(sources.items()):
            output_name = source_config.get("output_name", source_config["asset_name"])
            target_path = Path(settings.BASE_DIR) / source_config["target_dir"] / output_name
            with self.subTest(source=source_name):
                self.assertTrue(target_path.exists(), f"Missing fetched asset: {target_path}")
