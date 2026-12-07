"""The test runner of the project: Django's, without log messages in the test output."""

import logging.config
from typing import Any

from django.conf import settings
from django.test.runner import DiscoverRunner
from django.test.utils import override_settings


class QuietTestRunner(DiscoverRunner):
    """Runs the tests with the root logger writing to a NullHandler instead of the console.

    Many tests provoke warnings on purpose (an offline database, a forbidden request), and their messages would
    otherwise end up between the test results. `assertLogs` still sees them: it attaches its own handler.
    ``settings.LOGGING`` is overridden, not only the handlers of the root logger: importing :mod:`config.asgi` sets
    up Django, and with it the logging, once more.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        logging_config: dict[str, Any] = settings.LOGGING
        quiet = {**logging_config}
        # Without any handler, logging would print warnings to stderr anyway (logging.lastResort)
        quiet["handlers"] = {**quiet["handlers"], "null": {"class": "logging.NullHandler"}}
        quiet["root"] = {**quiet["root"], "handlers": ["null"]}
        self._quiet = override_settings(LOGGING=quiet)

    def setup_test_environment(self, **kwargs: Any) -> None:
        super().setup_test_environment(**kwargs)
        self._quiet.enable()
        logging.config.dictConfig(settings.LOGGING)

    def teardown_test_environment(self, **kwargs: Any) -> None:
        self._quiet.disable()
        logging.config.dictConfig(settings.LOGGING)
        super().teardown_test_environment(**kwargs)
