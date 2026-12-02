"""ASGI entry point of the Kraken web interface."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_asgi_application()

# The apps are ready now: apply the log level stored on the admin settings page.
from service.apply import apply_startup_settings  # noqa: E402  pylint: disable=wrong-import-position

apply_startup_settings()
