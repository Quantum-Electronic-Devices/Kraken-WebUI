"""
The format of the log messages of the application, the same as the one of uvicorn: ``INFO:     message``, with the
level in colour if the log goes to a terminal. uvicorn formats only its own messages, and it is not installed in
development, so the application has its own formatter.

:class:`RejectedHostFilter` shortens the messages of requests for a host name that is not allowed.
"""

import copy
import logging
import re
import sys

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


class LevelPrefixFormatter(logging.Formatter):
    """
    Prefix the message with its level like uvicorn, e.g. ``WARNING:  message``.

    Parameters
    ----------
    use_colours: bool or None, default=None
        Show the level in colour. None: only if stderr, where the console handler writes, is a terminal.
    """

    def __init__(self, use_colours: bool | None = None) -> None:
        super().__init__("%(levelprefix)s %(message)s")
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
