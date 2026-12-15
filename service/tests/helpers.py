"""Helpers for the tests of all apps that read the effective settings."""

import os
from unittest import mock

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
DEFAULT_MQTT = {"hosts": "default-broker", "username": None, "password": None, "topics": ["#"], "history_size": 1000}
DEFAULT_WEB = {"session_days": 14, "log_level": "INFO"}
DEFAULT_EMAIL = {
    "host": None,
    "port": 587,
    "security": "STARTTLS",
    "username": None,
    "password": None,
    "sender": None,
    "timeout": 10.0,
}

ENV_VARS = tuple(name for spec in effective.FIELDS for name in (spec.env_var, f"{spec.env_var}_FILE"))


def isolate_settings(test_case, environ=None):
    """
    Run a test without the settings variables of the environment and with an empty settings cache.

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
    effective.invalidate()
    test_case.addCleanup(effective.invalidate)
