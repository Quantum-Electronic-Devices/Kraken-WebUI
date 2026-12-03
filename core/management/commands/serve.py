"""
``python manage.py serve``: run the web interface with uvicorn, configured from the environment and ``.env``.

Started directly (``uvicorn config.asgi:application``), uvicorn binds its port before the web interface is imported
and has read ``.env``, so ``UVICORN_PORT`` and ``UVICORN_HOST`` in ``.env`` would have no effect. This command runs
after the settings have loaded ``.env`` (see ``config/settings.py``) and reads both with django-environ, so the same
rules apply as for every other setting: the real environment wins over ``.env``.

The Docker image keeps starting uvicorn directly; there the variables come from the container environment.
"""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand

from config.env import env

APPLICATION = "config.asgi:application"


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
        # The same options as the Docker image. FORWARDED_ALLOW_IPS is read by uvicorn from the environment, which
        # includes the variables of .env at this point.
        uvicorn.run(
            APPLICATION,
            host=host,
            port=port,
            reload=options["reload"],
            workers=1,
            proxy_headers=True,
            server_header=False,
            timeout_graceful_shutdown=5,
        )
