"""Helpers for the tests of all apps that read the effective settings."""

import os
from unittest import mock

import pymongo.errors
from bson import Int64, Timestamp

from config.tests.helpers import ignore_dotenv, read_environment_live
from service import effective

# The environment/default layer used by the tests: "default" values that differ from the built-in defaults.
DEFAULT_CONFIG_DATABASE = {
    "host": "mongodb://default:27017",
    "username": None,
    "password": None,
    "database": "sensor_config",
    "timeout": 2.0,
}
DEFAULT_DATA_DATABASE = {"host": None, "username": None, "password": None, "database": "sensors", "timeout": 5.0}
DEFAULT_MQTT = {
    "hosts": "default-broker",
    "username": None,
    "password": None,
    "topics": ["#"],
    "history_size": 1000,
    "tls_insecure": False,
}
DEFAULT_WEB = {"session_days": 14, "log_level": "INFO"}
DEFAULT_EMAIL = {
    "host": None,
    "username": None,
    "password": None,
    "sender": None,
    "timeout": 10.0,
}

# The parts of the response of the server that must never be logged or shown: pymongo appends the whole response to the
# message of an OperationFailure, with the cluster time and its signature.
SERVER_RESPONSE_PARTS = ("full error", "clusterTime", "signature", "keyId", "operationTime")

ENV_VARS = tuple(name for spec in effective.FIELDS for name in (spec.env_var, f"{spec.env_var}_FILE"))


def isolate_settings(test_case, environ=None):
    """
    Run a test without the settings variables of the environment and of the ``.env`` file, with an empty settings
    cache, and with the environment read at every use, so that the test can set variables.

    The effective settings then come from the settings page (if a test stores some) and from ``override_settings``.

    Parameters
    ----------
    test_case: TestCase
        The test, used to register the cleanup.
    environ: dict or None
        Variables to set for the test.
    """
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test_case.addCleanup(patcher.stop)
    for name in ENV_VARS:
        os.environ.pop(name, None)
    os.environ.update(environ or {})
    ignore_dotenv(test_case)
    read_environment_live(test_case)
    effective.invalidate()
    test_case.addCleanup(effective.invalidate)


def refused_by_server(message, code=13, code_name="Unauthorized", **changes):
    """
    An OperationFailure as pymongo raises it for an error of the server: its message ends with ``, full error: ...``,
    the whole response, including the cluster time with its signature. ``changes`` replaces fields of the response,
    None removes them.
    """
    response = {
        "ok": 0.0,
        "errmsg": message,
        "code": code,
        "codeName": code_name,
        "$clusterTime": {
            "clusterTime": Timestamp(1766232000, 1),
            "signature": {"hash": b"\x8f\x1e\xa0\x13\x02\x9b", "keyId": Int64(7451193822001234945)},
        },
        "operationTime": Timestamp(1766232000, 1),
    } | changes
    return pymongo.errors.OperationFailure(
        message, code, {name: value for name, value in response.items() if value is not None}
    )
