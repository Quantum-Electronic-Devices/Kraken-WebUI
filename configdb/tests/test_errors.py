"""Tests of the errors of the repository of the configuration database."""

import pymongo.errors
from django.test import SimpleTestCase

from configdb.errors import DatabaseRefused, DatabaseUnavailable, database_error
from service.tests.helpers import SERVER_RESPONSE_PARTS, refused_by_server


class DatabaseErrorTests(SimpleTestCase):
    """The classification of the errors of pymongo."""

    def test_unreachable(self):
        """Errors without an answer of the server: the database is unavailable."""
        for error in (pymongo.errors.ServerSelectionTimeoutError("No servers"), pymongo.errors.AutoReconnect("reset")):
            self.assertIsInstance(database_error(error, "db"), DatabaseUnavailable)
        # The answer of the server that pymongo appends is left out
        error = pymongo.errors.AutoReconnect("connection reset, full error: {'ok': 0.0,\n 'errmsg': 'x'}")
        self.assertEqual(str(database_error(error, "db")), "connection reset")

    def test_not_primary(self):
        """A write to a secondary member of a replica set: a message for the administrator, without the raw answer."""
        details = {"ok": 0.0, "errmsg": "not primary", "code": 10107, "codeName": "NotWritablePrimary"}
        error = pymongo.errors.NotPrimaryError(f"not primary, full error: {details}", details)
        refused = database_error(error, "db")
        self.assertIsInstance(refused, DatabaseRefused)
        self.assertTrue(
            str(refused).startswith("The configuration database cannot save changes: the web interface is ")
        )
        self.assertIn("remove directConnection=true from the host on the settings page", str(refused))
        self.assertNotIn("full error", str(refused))

    def test_refused(self):
        """Answers with an error: the reason, with hints for privileges and authentication."""
        failed = pymongo.errors.OperationFailure(
            "Authentication failed.",
            18,
            {"errmsg": "Authentication failed.", "code": 18, "codeName": "AuthenticationFailed"},
        )
        self.assertEqual(
            str(database_error(failed, "db")),
            "The configuration database refused the request (AuthenticationFailed): Authentication failed. Check the "
            "username and password of the configuration database on the settings page.",
        )
        rule = pymongo.errors.WriteError(
            "Document failed validation", 121, {"errmsg": "Document failed validation", "code": 121}
        )
        self.assertEqual(
            str(database_error(rule, "db")),
            "The configuration database refused the request (error 121): Document failed validation.",
        )
        bare = pymongo.errors.OperationFailure("Something", 2)
        self.assertEqual(
            str(database_error(bare, "db")), "The configuration database refused the request (error 2): Something."
        )

    def test_refused_without_server_response(self):
        """Only the message of the server, never its whole response with the signed cluster time."""
        error = refused_by_server('not authorized on db to execute command { insert: "Host", ordered: true }')
        message = str(database_error(error, "db"))
        self.assertEqual(
            message,
            "The configuration database refused the request (Unauthorized): not authorized on db to execute command "
            "insert. The database user needs the role readWrite on the database db.",
        )
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, message)
