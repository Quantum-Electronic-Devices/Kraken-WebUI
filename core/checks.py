"""System checks of the core app."""

from django.conf import settings
from django.core.checks import CheckMessage, Warning, register  # pylint: disable=redefined-builtin

from core import git_assets


@register()
def check_git_assets(**kwargs) -> list[CheckMessage]:  # pylint: disable=unused-argument
    """
    Warn when assets downloaded by ``sync-git-assets`` (the QED logos) are missing.

    The Docker build downloads them, a local installation needs ``manage.py sync_git_assets``. The pages still work
    without them, they just show a text instead of the logo.
    """
    try:
        missing = git_assets.missing_targets(settings.BASE_DIR)
    except (OSError, ValueError):  # No (valid) pyproject.toml, e.g. an installed package: nothing to check.
        return []
    if not missing:
        return []
    return [
        Warning(
            f"Assets downloaded from GitHub releases are missing: {', '.join(str(path) for path in missing)}.",
            hint=(
                "Run `python manage.py sync_git_assets` with GITHUB_TOKEN set to a token with read access to the "
                "QED Logos repository, or after `gh auth login`. Until then a text is shown instead of the logo."
            ),
            id="core.W001",
        )
    ]
