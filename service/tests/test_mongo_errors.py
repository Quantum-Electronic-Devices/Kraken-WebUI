"""Tests of the messages of the errors of pymongo."""

import pymongo.errors
from django.test import SimpleTestCase

from service.mongo_errors import error_message
from service.tests.helpers import SERVER_RESPONSE_PARTS, refused_by_server


class ErrorMessageTests(SimpleTestCase):
    """The message of the server, never its whole response, and never a password."""

    def assert_no_response(self, message):
        """Assert that `message` contains no part of the response of the server."""
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, message)

    def test_operation_failure(self):
        """An error of the server: its errmsg, without the cluster time and its signature."""
        error = refused_by_server('not authorized on sensor_config to execute command { find: "Host" }')
        self.assertIn("keyId", str(error))  # pymongo appends the whole response
        message = error_message(error)
        self.assertEqual(message, 'not authorized on sensor_config to execute command { find: "Host" }')
        self.assert_no_response(message)

    def test_operation_failure_without_errmsg(self):
        """Without a message of the server, the text of the error without the response appended."""
        cases = {
            "no details": pymongo.errors.OperationFailure("Authentication failed.", 18),
            "no errmsg": refused_by_server("Authentication failed.", errmsg=None),
            "empty errmsg": refused_by_server("Authentication failed.", errmsg=""),
            "not a string": refused_by_server("Authentication failed.", errmsg={"text": "x"}),
        }
        for name, error in cases.items():
            message = error_message(error)
            self.assertEqual(message, "Authentication failed.", name)
            self.assert_no_response(message)

    def test_other_errors(self):
        """Other errors: their text, without the response of the server that pymongo appends to some."""
        details = {"ok": 0.0, "errmsg": "x", "$clusterTime": {"signature": {"hash": b"h", "keyId": 1}}}
        cases = {
            pymongo.errors.AutoReconnect(f"connection reset, full error: {details}"): "connection reset",
            pymongo.errors.AutoReconnect("reset, full error: {'ok': 0.0,\n 'errmsg': 'x'}"): "reset",
            pymongo.errors.ServerSelectionTimeoutError("db:27017: [Errno 111] Connection refused"): (
                "db:27017: [Errno 111] Connection refused"
            ),
            ValueError("Port must be an integer between 0 and 65535: 'x'"): (
                "Port must be an integer between 0 and 65535: 'x'"
            ),
        }
        for error, expected in cases.items():
            self.assertEqual(error_message(error), expected)
        self.assert_no_response(error_message(pymongo.errors.WriteConcernError("timeout", 64, details)))

    def test_passwords_are_redacted(self):
        """The password of a connection string is hidden, in the message of the server as in any other text."""
        for error in (
            pymongo.errors.InvalidURI("Invalid URI mongodb://kraken:s%40cret@db, full error: {'operationTime': 1}"),
            refused_by_server("bad host mongodb://kraken:s%40cret@db"),
        ):
            message = error_message(error)
            self.assertIn("mongodb://kraken:********@db", message)
            self.assertNotIn("s%40cret", message)
            self.assert_no_response(message)
