"""Helpers for the tests that read the settings from the environment."""

from unittest import mock

from config.env_models import SETTINGS, ServerSettings

# All models of config.env_models
MODELS = (*SETTINGS, ServerSettings)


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
