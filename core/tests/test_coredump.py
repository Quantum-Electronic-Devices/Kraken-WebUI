"""Tests of the protection against core dumps (core.coredump)."""

import ctypes
import errno
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock, skipUnless

from django.test import SimpleTestCase

from core.coredump import disable_core_dumps

# Prints if the process is dumpable (PR_GET_DUMPABLE) after the import of the application
SERVER = "import config.asgi, ctypes; print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"


class CoreDumpTests(SimpleTestCase):
    """The kernel writes no core dump of the server."""

    @skipUnless(sys.platform == "linux", "Only Linux has prctl()")
    def test_server(self):
        """The process that runs the application is not dumpable. Another process, as the mark cannot be undone here."""
        environment = {**os.environ, "DJANGO_DATABASE_PATH": ":memory:"}
        command = [sys.executable, "-c", SERVER]
        result = subprocess.run(command, capture_output=True, text=True, check=False, env=environment)
        self.assertEqual(result.stdout.splitlines()[-1:], ["0"], result.stderr)

    def test_refused(self):
        """A failure is logged and does not stop the server."""

        def refuse(*args):  # pylint: disable=unused-argument
            ctypes.set_errno(errno.EPERM)
            return -1

        with mock.patch("ctypes.CDLL", return_value=SimpleNamespace(prctl=refuse)):
            with self.assertLogs("core.coredump", "WARNING"):
                disable_core_dumps()

    def test_other_systems(self):
        """Nothing happens on a system without prctl()."""
        with mock.patch("ctypes.CDLL", return_value=SimpleNamespace()), self.assertNoLogs("core.coredump"):
            disable_core_dumps()
