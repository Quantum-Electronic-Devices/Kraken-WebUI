"""
``python manage.py serve``: run the web interface with uvicorn, configured from the environment and ``.env``.

Started directly (``uvicorn config.asgi:application``), uvicorn binds its port before the web interface is imported
and has read ``.env``, so ``UVICORN_PORT`` and ``UVICORN_HOST`` in ``.env`` would have no effect. This command reads
both like every other setting (:class:`config.env_models.ServerSettings`), so the same rules apply: the real
environment wins over ``.env``. So does ``FORWARDED_ALLOW_IPS``, which the command passes to uvicorn. The command sets
``UVICORN_HOST`` and ``UVICORN_PORT`` in the environment of the server it starts, so that its startup log shows the
address it listens on (see :mod:`core.banner`).

The Docker image keeps starting uvicorn directly; there the variables come from the container environment. Both use
the log config ``config/uvicorn_logging.json``, so the lines of uvicorn have the time and format of the application.
Either way the settings of Django validate the variables when they are loaded (:data:`config.env_models.SETTINGS`), so
an invalid ``UVICORN_PORT`` stops the server with the message of an invalid setting. ``--port`` is checked here.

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
from django.core.management.base import BaseCommand, CommandError
from pydantic import TypeAdapter, ValidationError

from config.env_models import Port, ServerSettings
from config.settings_sources import SettingsError, load_settings

APPLICATION = "config.asgi:application"
# The log config of uvicorn, relative to the project directory (see core.logformat)
LOG_CONFIG = "config/uvicorn_logging.json"
# Tells the settings of the started server to serve the static files from the source tree, see the module docstring
RELOAD_VARIABLE = "KRAKEN_SERVE_RELOAD"
PORT_ADAPTER = TypeAdapter(Port)


def checked_port(port: int) -> int:
    """
    Check the port given with ``--port`` like ``UVICORN_PORT``.

    Parameters
    ----------
    port: int
        The port given on the command line.

    Returns
    -------
    int
        The port.

    Raises
    ------
    SettingsError
        If the port is not one of 1 to 65535. The message names ``--port`` in place of a variable.
    """
    try:
        return PORT_ADAPTER.validate_python(port)
    except ValidationError as exc:
        raise SettingsError([("--port", error["msg"]) for error in exc.errors()]) from None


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
        parser.add_argument("--port", type=int, help="Override UVICORN_PORT (1 to 65535).")

    def handle(self, *args: Any, **options: Any) -> None:
        import uvicorn  # pylint: disable=import-outside-toplevel  # only installed with the "prod" extra

        try:
            (server,) = load_settings(ServerSettings)
            # Not "or": --port 0 is refused, it does not fall back to UVICORN_PORT
            port = server.uvicorn_port if options["port"] is None else checked_port(options["port"])
        except SettingsError as exc:
            raise CommandError(str(exc)) from None
        host = options["host"] or server.uvicorn_host
        self.stdout.write(f"Serving the web interface on http://{host}:{port}/")
        # The server processes of uvicorn inherit the environment and load the settings again
        os.environ["UVICORN_HOST"], os.environ["UVICORN_PORT"] = host, str(port)
        reload = options["reload"]
        if reload:
            os.environ[RELOAD_VARIABLE] = "true"
        # The same options as the Docker image
        uvicorn.run(
            APPLICATION,
            host=host,
            port=port,
            workers=1,
            proxy_headers=True,
            # None: uvicorn reads FORWARDED_ALLOW_IPS from the environment, else it trusts 127.0.0.1
            forwarded_allow_ips=server.forwarded_allow_ips,
            server_header=False,
            timeout_graceful_shutdown=5,
            log_config=str(settings.BASE_DIR / LOG_CONFIG),
            reload=reload,
            # uvicorn warns about these options without reload
            reload_dirs=reload_dirs(settings.BASE_DIR) if reload else None,
            reload_excludes=reload_excludes(settings.BASE_DIR) if reload else None,
        )
