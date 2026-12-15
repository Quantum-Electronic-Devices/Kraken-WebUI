"""App configuration of the service app."""

from django.apps import AppConfig


class ServiceConfig(AppConfig):
    """See the package docstring."""

    name = "service"

    def ready(self) -> None:
        """Connect the signal handlers that keep the settings cache up to date and register the system checks."""
        # pylint: disable-next=import-outside-toplevel,unused-import
        from service import checks, signals  # noqa: F401
