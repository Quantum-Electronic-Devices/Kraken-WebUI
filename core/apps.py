"""App configuration of the core app."""

from django.apps import AppConfig


class CoreConfig(AppConfig):
    """Shared views and helpers."""

    name = "core"

    def ready(self) -> None:
        # Registers the system checks.
        from core import checks  # noqa: F401 pylint: disable=import-outside-toplevel,unused-import
