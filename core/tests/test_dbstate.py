"""Tests of the log message of a change of the state of a database."""

import logging

from django.test import SimpleTestCase

from core import dbstate

logger = logging.getLogger("core.tests.dbstate")


class LogStateTests(SimpleTestCase):
    """Offline and read-only are warnings with the reason, the other states an info, with the server if known."""

    def test_problems_are_warnings(self):
        """An offline or read-only database is logged as a warning with the reason."""
        with self.assertLogs(logger, "INFO") as logs:
            dbstate.log_state(logger, "The database", dbstate.DISCONNECTED, "Connection refused", "db:5432")
            dbstate.log_state(logger, "The database", dbstate.READ_ONLY, "A standby server.")
        self.assertEqual(
            logs.output,
            [
                "WARNING:core.tests.dbstate:The database is offline: Connection refused",
                "WARNING:core.tests.dbstate:The database is read-only: A standby server.",
            ],
        )

    def test_other_states_are_infos(self):
        """The other states are logged as an info, with the address of the server if it is known."""
        with self.assertLogs(logger, "INFO") as logs:
            dbstate.log_state(logger, "The database", dbstate.CONNECTING)
            dbstate.log_state(logger, "The database", dbstate.CONNECTED, server="[::1]:5432")
        self.assertEqual(
            logs.output,
            [
                "INFO:core.tests.dbstate:The database is connecting.",
                "INFO:core.tests.dbstate:The database is connected ([::1]:5432).",
            ],
        )
