"""
``python manage.py serve``: run the web interface with uvicorn, configured from the environment and ``.env``.

Started directly (``uvicorn config.asgi:application``), uvicorn binds its port before the web interface is imported
and has read ``.env``, so ``UVICORN_PORT`` and ``UVICORN_HOST`` in ``.env`` would have no effect. This command runs
after the settings have loaded ``.env`` (see ``config/settings.py``) and reads both with django-environ, so the same
rules apply as for every other setting: the real environment wins over ``.env``.

The Docker image keeps starting uvicorn directly; there the variables come from the container environment. Both use
the log config ``config/uvicorn_logging.json``, so the lines of uvicorn have the time and format of the application.

With ``--reload`` only the Python packages of the project are watched, not the whole working directory. That
directory may hold a virtual environment, ``node_modules`` or the data directory, and watching them keeps a CPU core
busy, especially with uvicorn's fallback reloader (``StatReload``), which polls every file four times a second. The
``dev`` dependency group installs ``watchfiles``, so that uvicorn waits for change notifications of the operating
system instead. Changes of the tests (the ``tests`` packages and the test runner) do not restart the server: it does not
run them.

With ``--reload`` the static files are also served from the source tree, like in debug mode, also when debug mode is
off: the pages then never use the list of hashed files written by ``collectstatic``, so a new or changed JavaScript or
CSS file works at once. The command sets ``KRAKEN_SERVE_RELOAD`` for the server it starts, see ``config/settings.py``.
"""

import os
from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from config.env import env

APPLICATION = "config.asgi:application"
# The log config of uvicorn, relative to the project directory (see core.logformat)
LOG_CONFIG = "config/uvicorn_logging.json"
# Tells the settings of the started server to serve the static files from the source tree, see the module docstring
RELOAD_VARIABLE = "KRAKEN_SERVE_RELOAD"


def reload_dirs(base_dir: Path) -> list[str]:
    """
    Return the directories watched with ``--reload``: the Python packages at the top level of the project.

    Parameters
    ----------
    base_dir: Path
        The project directory, which contains ``manage.py``.

    Returns
    -------
    list of str
        The package directories, sorted by name.
    """
    return sorted(str(path.parent) for path in base_dir.glob("*/__init__.py"))


def reload_excludes(base_dir: Path) -> list[str]:
    """
    Return what is not watched with ``--reload``: the tests, which the server does not run.

    Parameters
    ----------
    base_dir: Path
        The project directory, which contains ``manage.py``.

    Returns
    -------
    list of str
        The ``tests`` directories of the packages, sorted by name, and the pattern of the test runner. uvicorn takes
        the existing directories as directories, everything else as a pattern matched against the end of the path.
    """
    tests = sorted(str(path) for path in base_dir.glob("*/tests") if path.is_dir())
    return [*tests, "core/testrunner.py"]


class Command(BaseCommand):
    """Run the web interface with uvicorn on ``UVICORN_HOST``:``UVICORN_PORT``."""

    help = "Run the web interface with uvicorn. Host and port come from UVICORN_HOST and UVICORN_PORT (also in .env)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--reload", action="store_true", help="Restart the server when the code changes.")
        parser.add_argument("--host", help="Override UVICORN_HOST.")
        parser.add_argument("--port", type=int, help="Override UVICORN_PORT.")

    def handle(self, *args: Any, **options: Any) -> None:
        import uvicorn  # pylint: disable=import-outside-toplevel  # only installed with the "prod" extra

        host = options["host"] or env.str("UVICORN_HOST", default="127.0.0.1")
        port = options["port"] or env.int("UVICORN_PORT", default=8000)
        self.stdout.write(f"Serving the web interface on http://{host}:{port}/")
        reload = options["reload"]
        if reload:
            # The server processes of uvicorn inherit the environment and load the settings again
            os.environ[RELOAD_VARIABLE] = "true"
        # The same options as the Docker image. FORWARDED_ALLOW_IPS is read by uvicorn from the environment, which
        # includes the variables of .env at this point.
        uvicorn.run(
            APPLICATION,
            host=host,
            port=port,
            workers=1,
            proxy_headers=True,
            server_header=False,
            timeout_graceful_shutdown=5,
            log_config=str(settings.BASE_DIR / LOG_CONFIG),
            reload=reload,
            # uvicorn warns about these options without reload
            reload_dirs=reload_dirs(settings.BASE_DIR) if reload else None,
            reload_excludes=reload_excludes(settings.BASE_DIR) if reload else None,
        )
