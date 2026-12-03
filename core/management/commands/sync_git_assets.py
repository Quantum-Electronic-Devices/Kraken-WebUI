"""Download the assets pinned in pyproject.toml (the QED logos) for a local installation."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from core import git_assets


class Command(BaseCommand):
    """
    Run the asset sync of ``sync-git-assets`` against the project root of the settings.

    The Docker build downloads the assets itself. Outside Docker nothing does, so this command has to be run once
    after the installation and after every update of a version file (e.g. ``.logos_version``).
    """

    help = (
        "Download the assets configured in [tool.git_assets] of pyproject.toml (the QED logos) from GitHub "
        "releases into the static folder. The token is read from GITHUB_TOKEN or, if unset, from `gh auth token`."
    )
    # The system checks would only repeat the warning about the missing assets this command downloads.
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("sources", nargs="*", help="Source names to sync. Defaults to all configured sources.")
        parser.add_argument("--dry-run", action="store_true", help="Print download actions without downloading.")

    def handle(self, *args, **options) -> None:
        try:
            git_assets.sync_sources(options["sources"], dry_run=options["dry_run"], root=settings.BASE_DIR)
        except (OSError, RuntimeError, ValueError) as error:  # URLError is an OSError (e.g. no network)
            raise CommandError(str(error)) from error
