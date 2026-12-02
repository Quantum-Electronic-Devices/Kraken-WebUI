"""App configuration of the service app."""

from django.apps import AppConfig


class ServiceConfig(AppConfig):
    """See the package docstring."""

    name = "service"

    def ready(self) -> None:
        """Connect the signal handlers that keep the settings cache up to date."""
        from service import signals  # pylint: disable=import-outside-toplevel,unused-import  # noqa: F401
