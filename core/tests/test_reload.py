"""Tests of the reloaders of ``python manage.py serve --reload``, which also watch the ``.env`` file."""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase
from uvicorn import Config
from uvicorn.supervisors.basereload import BaseReload
from watchfiles import Change

from core.reload import StatEnvReload, env_reloader
from core.watchreload import WatchEnvReload

# How long a test waits for the operating system to report a change
TIMEOUT = 30.0


class ReloaderTestCase(SimpleTestCase):
    """A project directory with a package, a virtual environment and a ``.env`` file."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(directory.cleanup)
        # The watchers report resolved paths
        self.base = Path(directory.name).resolve()
        self.package = self.base / "web"
        self.package.mkdir()
        self.code = self.package / "views.py"
        self.code.touch()
        (self.base / ".venv").mkdir()
        self.env_file = self.base / ".env"
        # Without log_config: uvicorn would set up its loggers with its own handlers for the rest of the tests
        self.config = Config("config.asgi:application", reload=True, reload_dirs=[str(self.package)], log_config=None)

    def target(self, sockets):
        """The server, never started by the tests."""
        raise AssertionError("not reached")  # pragma: no cover


class StatEnvReloadTests(ReloaderTestCase):
    """Without watchfiles, the .env file is compared like the Python files."""

    def reloader(self):
        """Create the reloader."""
        return StatEnvReload(self.config, self.target, [], self.env_file)

    def test_changed_env_file_restarts(self):
        """A change of the .env file restarts the server, like a change of the code."""
        self.env_file.write_text("MQTT_HOST=broker-at-start\n", encoding="utf-8")
        reloader = self.reloader()
        reloader.should_exit.wait = mock.Mock(return_value=False)  # Do not wait between the comparisons
        self.assertIsNone(reloader.should_restart())  # The first look remembers the files
        self.assertIsNone(reloader.should_restart())
        later = time.time() + 60
        os.utime(self.env_file, (later, later))
        self.assertEqual(reloader.should_restart(), [self.env_file])
        reloader.mtimes.clear()  # As after the restart
        self.assertIsNone(reloader.should_restart())
        os.utime(self.code, (later, later))
        self.assertEqual(reloader.should_restart(), [self.code])

    def test_without_env_file(self):
        """Without a .env file, only the code is compared."""
        reloader = self.reloader()
        reloader.should_exit.wait = mock.Mock(return_value=False)
        self.assertIsNone(reloader.should_restart())
        self.assertEqual(set(reloader.mtimes), {self.code})


class EnvReloaderTests(ReloaderTestCase):
    """The reloader is chosen like uvicorn chooses its own."""

    def test_with_watchfiles(self):
        """With watchfiles, the changes are reported by the operating system."""
        reloader = env_reloader(self.config, self.target, [], self.env_file)
        self.assertIsInstance(reloader, WatchEnvReload)
        self.assertEqual(vars(reloader)["env_file"], self.env_file)

    def test_without_watchfiles(self):
        """Without watchfiles, the files are compared."""
        with mock.patch.dict(sys.modules, {"core.watchreload": None}):
            reloader = env_reloader(self.config, self.target, [], self.env_file)
        self.assertIsInstance(reloader, StatEnvReload)
        self.assertEqual(vars(reloader)["env_file"], self.env_file)


class WatchEnvReloadTests(ReloaderTestCase):
    """With watchfiles, the project directory is watched for the .env file, next to the directories of uvicorn."""

    def reloader(self):
        """Create the reloader. It does not wait between the changes."""
        reloader = WatchEnvReload(self.config, self.target, [], self.env_file)
        reloader.config.reload_delay = 0
        self.addCleanup(reloader.should_exit.set)
        return reloader

    def start(self, reloader, code_changes=(), env_changes=()):
        """
        Start the reloader without a server, with watchers that report the given changes and then, like those of
        watchfiles, wait until the reloader is told to exit.
        """

        def watcher(changes):
            yield from changes
            reloader.should_exit.wait()

        reloader.watcher, reloader.env_watcher = watcher(code_changes), watcher(env_changes)
        with mock.patch.object(BaseReload, "startup") as startup:
            reloader.startup()
        startup.assert_called_once_with()

    def test_only_the_project_directory_itself_is_watched(self):
        """The directories next to .env, e.g. a virtual environment, are not watched: only the directory itself."""
        with mock.patch("core.watchreload.watch") as watch:
            reloader = self.reloader()
        watch.assert_called_once()
        self.assertEqual(watch.call_args.args, (self.base,))
        self.assertFalse(watch.call_args.kwargs["recursive"])
        self.assertIs(watch.call_args.kwargs["stop_event"], reloader.should_exit)

    def test_changes_of_both_watchers_restart(self):
        """The .env file and the code restart the server; other files do not."""
        reloader = self.reloader()
        ignored = {(Change.modified, str(self.package / "notes.txt"))}
        self.start(
            reloader,
            code_changes=[{(Change.modified, str(self.code))}, ignored],
            env_changes=[{(Change.added, str(self.env_file))}],
        )
        # The watchers report independently of each other
        restarts = [reloader.should_restart() for _ in range(3)]
        self.assertCountEqual(restarts, [[self.code], [], [self.env_file]])
        self.assertLess(restarts.index([self.code]), restarts.index([]))

    def test_exit(self):
        """A reloader that is told to exit stops, also while it waits for a change."""
        reloader = self.reloader()
        self.start(reloader)
        # Not told while it pauses: the watchers stop and end the wait for a change
        with mock.patch.object(reloader, "pause", reloader.should_exit.set), self.assertRaises(StopIteration):
            reloader.should_restart()
        with self.assertRaises(StopIteration):
            reloader.should_restart()

    def test_operating_system_reports_the_env_file(self):
        """
        The watcher reports the .env file when it is replaced, as editors do, and nothing else of the project
        directory.
        """
        reloader = self.reloader()
        seen = []
        watching = threading.Thread(target=lambda: seen.append(next(reloader.env_watcher)), daemon=True)
        watching.start()
        deadline = time.monotonic() + TIMEOUT
        # The watcher does not tell when it is ready, so the files are written until it reports a change
        while watching.is_alive() and time.monotonic() < deadline:
            (self.base / "notes.txt").write_text("ignored\n", encoding="utf-8")
            (self.base / ".venv" / ".env").write_text("ignored\n", encoding="utf-8")
            (self.base / ".env.new").write_text("MQTT_HOST=broker-later\n", encoding="utf-8")
            os.replace(self.base / ".env.new", self.env_file)
            watching.join(0.05)
        reloader.should_exit.set()
        watching.join(TIMEOUT)
        self.assertEqual({path for changes in seen for _, path in changes}, {str(self.env_file)})
