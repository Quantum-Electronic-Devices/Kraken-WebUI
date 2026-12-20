"""
The messages of the errors of pymongo, for the log, the status of the configuration database and the API responses.

The text of some errors contains the whole response of the server: pymongo appends ``, full error: {...}``, including
the cluster time with its signature (``$clusterTime``) and the ``operationTime``. :func:`error_message` leaves it out
and hides the passwords of connection strings.
"""

import re

import pymongo.errors

from service import mongo_uri

__all__ = ["FULL_ERROR", "error_message"]

# pymongo appends the whole response of the server to some messages
FULL_ERROR = re.compile(r", full error: .*$", re.DOTALL)


def error_message(exc: BaseException) -> str:
    """
    Return the message of an error without the response of the server and without passwords.

    Parameters
    ----------
    exc: BaseException
        The error, usually a :class:`pymongo.errors.PyMongoError`. The driver also raises others, e.g. a ValueError
        for an invalid port, which may echo parts of the connection string.

    Returns
    -------
    str
        The message of the server (``errmsg``) of a :class:`pymongo.errors.OperationFailure`, otherwise the text of the
        error without the response of the server that pymongo appends. The password of every connection string in it
        is replaced with :data:`service.mongo_uri.MASK`.
    """
    message = None
    if isinstance(exc, pymongo.errors.OperationFailure):
        message = (exc.details or {}).get("errmsg")
    if not isinstance(message, str) or not message:
        message = FULL_ERROR.sub("", str(exc))
    return mongo_uri.redact(message)
