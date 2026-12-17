"""
The format of the log messages: the time, then the level like uvicorn, then the message, e.g.
``2026-12-16 08:40:05.853 INFO:     message``, with the level in colour if the log goes to a terminal. The time is the
local time (``TZ``), with milliseconds, like the log of the Kraken sensor daemon.

The application logs through the settings (``LOGGING``). uvicorn configures its own loggers before the application is
imported, so it is given the same formatter with ``config/uvicorn_logging.json`` (``--log-config``, also used by
``manage.py serve``): its lines (startup, access log, errors) look the same.

Django has a console handler of its own on the logger ``django``, which writes in debug mode. Its messages also reach
the handler of the application, so each would be logged twice, once without the time: :func:`configure` removes it.
"""

import copy
import logging
import logging.config
import re
import sys
from typing import Any

# The colours of the levels, as uvicorn shows them (ANSI escape codes)
LEVEL_COLOURS = {
    logging.DEBUG: "\033[36m",  # cyan
    logging.INFO: "\033[32m",  # green
    logging.WARNING: "\033[33m",  # yellow
    logging.ERROR: "\033[31m",  # red
    logging.CRITICAL: "\033[91m",  # bright red
}
RESET = "\033[0m"
# "WARNING:" and "CRITICAL:" are the longest prefixes uvicorn aligns the messages for
PREFIX_WIDTH = 9
# The time in front of every message, completed with the milliseconds
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def configure(config: dict[str, Any]) -> None:
    """
    Set up the logging with ``settings.LOGGING`` (the setting ``LOGGING_CONFIG``), then remove the console handler
    Django added to the logger ``django`` before, see the module docstring.

    Parameters
    ----------
    config: dict
        The logging configuration, ``settings.LOGGING``.
    """
    logging.config.dictConfig(config)
    django_logger = logging.getLogger("django")
    for handler in list(django_logger.handlers):
        if isinstance(handler, logging.StreamHandler):
            django_logger.removeHandler(handler)


class LevelPrefixFormatter(logging.Formatter):
    """
    Prefix the message with the time and its level like uvicorn, e.g. ``2026-12-16 08:40:05.853 WARNING:  message``.

    Parameters
    ----------
    use_colours: bool or None, default=None
        Show the level in colour. None: only if stderr, where the console handler writes, is a terminal.
    """

    def __init__(self, use_colours: bool | None = None) -> None:
        super().__init__("%(asctime)s.%(msecs)03d %(levelprefix)s %(message)s", datefmt=TIME_FORMAT)
        self.use_colours = sys.stderr.isatty() if use_colours is None else use_colours

    def formatMessage(self, record: logging.LogRecord) -> str:
        """Format a copy of the record with the level prefix, leaving the record to the other handlers as it is."""
        record = copy.copy(record)
        name = record.levelname
        padding = " " * (PREFIX_WIDTH - len(name) - 1)
        if self.use_colours and record.levelno in LEVEL_COLOURS:
            name = f"{LEVEL_COLOURS[record.levelno]}{name}{RESET}"
        record.levelprefix = f"{name}:{padding}"
        return super().formatMessage(record)


class RejectedHostFilter(logging.Filter):
    """
    Log a request for a host name that is not in ``DJANGO_ALLOWED_HOSTS`` as one warning, without the traceback.

    Django answers such a request with 400 and logs it as an error with its traceback (the logger
    ``django.security.DisallowedHost``), e.g. for every request of a browser that uses another name or the address of
    the server. The message names the setting as Kraken reads it, ``DJANGO_ALLOWED_HOSTS``. The warning is dropped if
    the log level of the logger is above it.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Turn the record into a warning without the traceback."""
        record.msg = re.sub(r"\bALLOWED_HOSTS\b", "DJANGO_ALLOWED_HOSTS", record.getMessage())
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        record.levelno = logging.WARNING
        record.levelname = logging.getLevelName(logging.WARNING)
        return logging.getLogger(record.name).isEnabledFor(logging.WARNING)


class RequestClientFilter(logging.Filter):
    """
    Name the user and the address of the client in the messages Django logs about a request, e.g.
    ``Forbidden: /admin/ (user alice, 203.0.113.7)``.

    The user is only named if the request has loaded it already (Django caches it on the request): loading it here
    could query the database from the event loop. Without a loaded user, only the address is given. The address is the
    one uvicorn reports, behind a reverse proxy that of the client if uvicorn trusts the proxy (``--proxy-headers`` and
    ``FORWARDED_ALLOW_IPS``).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Append the user and the address to the message of a record that carries the request."""
        meta = getattr(getattr(record, "request", None), "META", None)
        if meta is None or getattr(record, "client_named", False):  # Once, also if the filter runs again
            return True
        record.client_named = True
        request = record.request  # type: ignore[attr-defined]
        user = getattr(request, "_cached_user", None) or getattr(request, "_acached_user", None)
        parts = []
        if user is not None:
            parts.append(f"user {user.get_username()}" if user.is_authenticated else "not signed in")
        if meta.get("REMOTE_ADDR"):
            parts.append(meta["REMOTE_ADDR"])
        if parts:
            record.msg = f"{record.getMessage()} ({', '.join(parts)})"
            record.args = ()
        return True
