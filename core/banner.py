"""
The banner the web interface logs when the server starts, like the one of the Kraken sensor daemon::

    WARNING:  #################################################
    WARNING:  Starting Kraken-WebUI v1.2.3 (Python 3.14.0, Django 6.1.4)...
    WARNING:  #################################################

It is a warning, so that it is shown at every log level up to warnings. In debug mode a warning follows.
"""

import logging
import platform

import django
from django.conf import settings

from core.version import app_version

logger = logging.getLogger(__name__)

RULE = "#" * 49


def log_banner() -> None:
    """Log the banner with the versions, and a warning in debug mode."""
    logger.warning(RULE)
    logger.warning(
        "Starting Kraken-WebUI v%s (Python %s, Django %s)...",
        app_version(),
        platform.python_version(),
        django.get_version(),
    )
    logger.warning(RULE)
    if settings.DEBUG:
        logger.warning("Debug mode is on. Never use it in production (DJANGO_DEBUG).")
