"""Tests of the ``serve`` management command."""

import importlib
import io
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from config import settings as settings_module
from config.env_models import ServerSettings
from config.tests.helpers import ignore_dotenv
from core.management.commands.serve import RELOAD_VARIABLE, reload_dirs, reload_excludes


class ServeCommandTests(SimpleTestCase):
    """``python manage.py serve`` starts uvicorn on the configured host and port."""

    def setUp(self):
        ignore_dotenv(self)

    def serve(self, *args, environ=None):
        """Run the command with uvicorn mocked and return the arguments uvicorn was started with."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, environ or {}, clear=True), mock.patch("uvicorn.run") as run:
            call_command("serve", *args, stdout=out)
        run.assert_called_once()
        return run.call_args, out.getvalue()

    def test_defaults(self):
        """Without configuration the server listens on localhost:8000 without reloading."""
        call, out = self.serve()
        self.assertEqual(call.args, ("config.asgi:application",))
        self.assertEqual(call.kwargs["host"], "127.0.0.1")
        self.assertEqual(call.kwargs["port"], 8000)
        self.assertFalse(call.kwargs["reload"])
        self.assertIsNone(call.kwargs["reload_dirs"])
        self.assertIsNone(call.kwargs["reload_excludes"])
        self.assertEqual(call.kwargs["workers"], 1)
        self.assertFalse(call.kwargs["server_header"])
        self.assertEqual(call.kwargs["log_config"], str(settings.BASE_DIR / "config" / "uvicorn_logging.json"))
        self.assertTrue(Path(call.kwargs["log_config"]).is_file())
        self.assertIn("http://127.0.0.1:8000/", out)
        self.assertIsNone(call.kwargs["forwarded_allow_ips"])

    def test_environment(self):
        """UVICORN_HOST, UVICORN_PORT and FORWARDED_ALLOW_IPS are read like the other settings."""
        environ = {"UVICORN_HOST": "0.0.0.0", "UVICORN_PORT": "8123", "FORWARDED_ALLOW_IPS": "192.0.2.7"}
        call, _ = self.serve("--reload", environ=environ)
        self.assertEqual((call.kwargs["host"], call.kwargs["port"]), ("0.0.0.0", 8123))
        self.assertEqual(call.kwargs["forwarded_allow_ips"], "192.0.2.7")
        self.assertTrue(call.kwargs["reload"])
        self.assertIn(str(settings.BASE_DIR / "realtime"), call.kwargs["reload_dirs"])
        self.assertIn(str(settings.BASE_DIR / "core" / "tests"), call.kwargs["reload_excludes"])

    def test_dotenv_file(self):
        """A port in the .env file is used. The server is told the address, for its startup log."""
        out = io.StringIO()
        seen = []

        def run(*_args, **kwargs):
            seen.append((kwargs["port"], os.environ.get("UVICORN_HOST"), os.environ.get("UVICORN_PORT")))

        with tempfile.TemporaryDirectory() as tmp_dir:
            dotenv = os.path.join(tmp_dir, ".env")
            with open(dotenv, "w", encoding="utf-8") as file:
                file.write("UVICORN_PORT=8456\n")
            with (
                mock.patch.dict(ServerSettings.model_config, {"env_file": dotenv}),
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("uvicorn.run", run),
            ):
                call_command("serve", stdout=out)
        self.assertEqual(seen, [(8456, "127.0.0.1", "8456")])

    def test_invalid_environment(self):
        """An invalid port stops the command with a message naming the variable, without its value."""
        with (
            mock.patch.dict(os.environ, {"UVICORN_PORT": "eighty"}, clear=True),
            mock.patch("uvicorn.run") as run,
            self.assertRaises(CommandError) as context,
        ):
            call_command("serve", stdout=io.StringIO())
        run.assert_not_called()
        self.assertEqual(
            str(context.exception),
            "Invalid settings:\n  UVICORN_PORT: Input should be a valid integer, unable to parse string as an integer",
        )

    def test_port_out_of_range(self):
        """A port outside 1 to 65535 stops the command like any other invalid setting."""
        cases = {
            "0": "Input should be greater than or equal to 1",
            "65536": "Input should be less than or equal to 65535",
        }
        for port, message in cases.items():
            with (
                self.subTest(port=port),
                mock.patch.dict(os.environ, {"UVICORN_PORT": port}, clear=True),
                mock.patch("uvicorn.run") as run,
                self.assertRaises(CommandError) as context,
            ):
                call_command("serve", stdout=io.StringIO())
            run.assert_not_called()
            self.assertEqual(str(context.exception), f"Invalid settings:\n  UVICORN_PORT: {message}")

    def test_port_limits(self):
        """The first and the last port are accepted."""
        for port in (1, 65535):
            with self.subTest(port=port):
                call, _ = self.serve(environ={"UVICORN_PORT": str(port)})
                self.assertEqual(call.kwargs["port"], port)

    def test_reload_serves_static_files_from_source(self):
        """With --reload the started server is told to serve the static files from the source tree; without, not."""
        seen = []

        def run(*_args, **_kwargs):
            seen.append(os.environ.get(RELOAD_VARIABLE))

        for args in (("--reload",), ()):
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch("uvicorn.run", run):
                call_command("serve", *args, stdout=io.StringIO())
        self.assertEqual(seen, ["true", None])

    def test_static_settings(self):
        """Without debug mode the static files come from collectstatic, unless the server was started with --reload."""
        plain = "django.contrib.staticfiles.storage.StaticFilesStorage"
        argv = ["uvicorn", "config.asgi:application"]
        try:
            with mock.patch.dict(os.environ, {"DJANGO_DEBUG": "false"}), mock.patch.object(sys, "argv", argv):
                os.environ.pop(RELOAD_VARIABLE, None)
                importlib.reload(settings_module)
                self.assertEqual(settings_module.STORAGES["staticfiles"]["BACKEND"], "core.storage.StaticFilesStorage")
                self.assertFalse(settings_module.SERVESTATIC_USE_FINDERS)
                os.environ[RELOAD_VARIABLE] = "true"
                importlib.reload(settings_module)
                self.assertEqual(settings_module.STORAGES["staticfiles"]["BACKEND"], plain)
                self.assertTrue(settings_module.SERVESTATIC_USE_FINDERS)
                self.assertTrue(settings_module.SERVESTATIC_AUTOREFRESH)
        finally:
            importlib.reload(settings_module)

    def test_command_line_wins(self):
        """--host and --port override the environment."""
        call, _ = self.serve("--host", "::1", "--port", "9000", environ={"UVICORN_PORT": "8123"})
        self.assertEqual((call.kwargs["host"], call.kwargs["port"]), ("::1", 9000))

    def test_port_option_out_of_range(self):
        """--port outside 1 to 65535 stops the command; 0 does not fall back to UVICORN_PORT."""
        cases = {
            "0": "Input should be greater than or equal to 1",
            "65536": "Input should be less than or equal to 65535",
        }
        for port, message in cases.items():
            with (
                self.subTest(port=port),
                mock.patch.dict(os.environ, {"UVICORN_PORT": "8123"}, clear=True),
                mock.patch("uvicorn.run") as run,
                self.assertRaises(CommandError) as context,
            ):
                call_command("serve", "--port", port, stdout=io.StringIO())
            run.assert_not_called()
            self.assertEqual(str(context.exception), f"Invalid settings:\n  --port: {message}")

    def test_port_option_limits(self):
        """The first and the last port are accepted with --port."""
        for port in (1, 65535):
            with self.subTest(port=port):
                call, _ = self.serve("--port", str(port))
                self.assertEqual(call.kwargs["port"], port)

    def test_reload_dirs(self):
        """Only the top-level Python packages are watched, not a virtual environment or node_modules next to them."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            for name in ("web", "config", ".venv", "node_modules", "data"):
                (base / name).mkdir()
            for name in ("web", "config"):
                (base / name / "__init__.py").touch()
            (base / "manage.py").touch()
            self.assertEqual(reload_dirs(base), [str(base / "config"), str(base / "web")])

    def test_reload_excludes(self):
        """The tests do not restart the server."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            for name in ("web/tests", "core/tests", "core/static"):
                (base / name).mkdir(parents=True)
            (base / "data").mkdir()
            (base / "data" / "tests").touch()  # not a directory
            self.assertEqual(
                reload_excludes(base),
                [str(base / "core" / "tests"), str(base / "web" / "tests"), "core/testrunner.py"],
            )

    def test_uvicorn_ignores_the_tests(self):
        """uvicorn's file filter of --reload ignores the tests, but not the code."""
        from uvicorn.config import Config  # pylint: disable=import-outside-toplevel
        from uvicorn.supervisors.watchfilesreload import FileFilter  # pylint: disable=import-outside-toplevel

        base = settings.BASE_DIR
        # Without log_config: uvicorn would set up its loggers with its own handlers for the rest of the tests
        config = Config("config.asgi:application", reload=True, reload_excludes=reload_excludes(base), log_config=None)
        file_filter = FileFilter(config)
        self.assertFalse(file_filter(base / "core" / "tests" / "test_serve.py"))
        self.assertFalse(file_filter(base / "core" / "testrunner.py"))
        self.assertTrue(file_filter(base / "core" / "views.py"))
        self.assertTrue(file_filter(base / "config" / "settings.py"))
