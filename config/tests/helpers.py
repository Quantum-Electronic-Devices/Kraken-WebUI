"""Helpers for the tests that read the settings from the environment."""

from unittest import mock

from config import env_models
from config.env_models import SETTINGS
from config.settings_sources import read_settings

# All models of config.env_models
MODELS = SETTINGS


def ignore_dotenv(test_case):
    """
    Read the settings without the ``.env`` file next to ``manage.py`` during a test, e.g. that of a developer.

    Parameters
    ----------
    test_case: TestCase
        The test, used to register the cleanup.
    """
    for model in MODELS:
        patcher = mock.patch.dict(model.model_config, {"env_file": None})
        patcher.start()
        test_case.addCleanup(patcher.stop)


class LiveSettings(dict):
    """The settings read at the start of the server, replaced by settings read whenever they are looked up."""

    def __missing__(self, model):
        return read_settings(model)


def read_environment_live(test_case):
    """
    Read the environment at every use during a test instead of once at the start of the server, so that the test can
    set variables for the code that uses :func:`config.env_models.startup_settings`.

    Parameters
    ----------
    test_case: TestCase
        The test, used to register the cleanup.
    """
    patcher = mock.patch.object(env_models, "_startup", LiveSettings())
    patcher.start()
    test_case.addCleanup(patcher.stop)


def keep_startup_settings(test_case):
    """
    Restore the settings read at the start of the server after a test that reads them again
    (:func:`config.env_models.load_environment`).

    Parameters
    ----------
    test_case: TestCase
        The test, used to register the cleanup.
    """
    patcher = mock.patch.dict(env_models._startup)  # pylint: disable=protected-access
    patcher.start()
    test_case.addCleanup(patcher.stop)
