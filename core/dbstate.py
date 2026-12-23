"""
The states of a database connection and the log message of a change of the state, shared by the status of the
configuration database (:mod:`configdb.status`) and the monitor of the sensor data database (:mod:`service.datapool`).
"""

import logging

CONNECTING = "connecting"
CONNECTED = "connected"
READ_ONLY = "read-only"
DISCONNECTED = "disconnected"

# The error of either database for users who are no admins: which database fails, and why, is for admins only
UNAVAILABLE_MESSAGE = "The database is unavailable."


def log_state(
    logger: logging.Logger, database: str, state: str, reason: str | None = None, server: str | None = None
) -> None:
    """
    Log the new state of a database: a warning if it is offline or read-only, else an info.

    Parameters
    ----------
    logger: logging.Logger
        The logger of the module that watches the database.
    database: str
        The database as the subject of the message, e.g. ``"The sensor data database"``.
    state: str
        The new state, e.g. :data:`CONNECTED`.
    reason: str or None, default=None
        Why the database is offline or read-only.
    server: str or None, default=None
        The address of the connected server, added to the message of the other states.
    """
    if state == DISCONNECTED:
        logger.warning("%s is offline: %s", database, reason)
    elif state == READ_ONLY:
        logger.warning("%s is read-only: %s", database, reason)
    elif server is not None:
        logger.info("%s is %s (%s).", database, state, server)
    else:
        logger.info("%s is %s.", database, state)
