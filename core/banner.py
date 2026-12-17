"""
The banner the web interface logs when the server starts, like the one of the Kraken sensor daemon::

    WARNING:  #################################################
    WARNING:  Starting Kraken-WebUI v1.2.3 (Python 3.14.0, Django 6.1.4)...
    WARNING:  Listening on http://0.0.0.0:8000 for host names: kraken.example.com, localhost
    WARNING:  #################################################

It is a warning, so that it is shown at every log level up to warnings. In debug mode a warning follows.

The address is the one uvicorn is started with: its options ``--host`` and ``--port``, else the environment variables
``UVICORN_HOST`` and ``UVICORN_PORT`` (set in the Docker image), else the defaults of uvicorn. The host names are
those of ``DJANGO_ALLOWED_HOSTS``.
"""

import logging
import os
import platform
import sys
from collections.abc import Mapping, Sequence

import django
from django.conf import settings

from core.version import app_version

logger = logging.getLogger(__name__)

RULE = "#" * 49
# The address and port uvicorn listens on by default
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = "8000"


def _option(argv: Sequence[str], name: str) -> str | None:
    """Return the value of the command line option ``name`` (``--name value`` or ``--name=value``), or None."""
    for index, argument in enumerate(argv):
        if argument == name and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith(f"{name}="):
            return argument.partition("=")[2]
    return None


def listen_address(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> str:
    """
    Return the URL uvicorn listens on, e.g. ``http://0.0.0.0:8000``.

    Parameters
    ----------
    argv: sequence of str or None, default=None
        The command line, default: the one of the process.
    environ: mapping or None, default=None
        The environment, default: the one of the process.

    Returns
    -------
    str
        The URL, an IPv6 address in brackets.
    """
    argv = sys.argv if argv is None else argv
    environ = os.environ if environ is None else environ
    host = _option(argv, "--host") or environ.get("UVICORN_HOST") or DEFAULT_HOST
    port = _option(argv, "--port") or environ.get("UVICORN_PORT") or DEFAULT_PORT
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def host_names() -> str:
    """Return the host names the web interface answers to (DJANGO_ALLOWED_HOSTS), for the banner."""
    hosts = [host for host in settings.ALLOWED_HOSTS if host]
    if "*" in hosts:
        return "any host name"
    return f"host names: {', '.join(hosts)}" if hosts else "no host name (DJANGO_ALLOWED_HOSTS is empty)"


def log_banner() -> None:
    """Log the banner with the versions, the address and the host names, and a warning in debug mode."""
    logger.warning(RULE)
    logger.warning(
        "Starting Kraken-WebUI v%s (Python %s, Django %s)...",
        app_version(),
        platform.python_version(),
        django.get_version(),
    )
    logger.warning("Listening on %s for %s", listen_address(), host_names())
    logger.warning(RULE)
    if settings.DEBUG:
        logger.warning(
            "Debug mode is on: DJANGO_DEBUG is set in %s. Never use it in production.", settings.DEBUG_SOURCE
        )
