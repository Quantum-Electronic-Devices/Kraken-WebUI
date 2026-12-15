"""
Change notifications of the live state, for the WebSocket connections (see :mod:`realtime.consumers`).

The sources of the live state call :func:`notify` with the name of the stream that changed, right where the state
changes:

``status``
    The state of the MQTT listener (connected, connecting, the broker, the last error), see :mod:`realtime.mqtt`.
``devices``
    The Kraken nodes, the hosts they serve and the devices the hosts see, see :mod:`realtime.presence`.
``channels``
    The channels of the hub, i.e. a new data point arrived, see :mod:`realtime.hub`.
``datadb``
    Whether the sensor data database is online, see :mod:`service.datapool`.
``configdb``
    Whether the configuration database is online, see :mod:`configdb.status`.
``settings``
    When and by whom the service settings were last changed (admins only), see :func:`service.effective.last_change`.
``profile``
    The name and the email address of the user of the connection, e.g. changed by an admin, see
    :func:`realtime.consumers.user_profile_changed`. It is sent to the connections of that user only.
``users``
    The user accounts (admins only), see :func:`realtime.consumers.users_changed`.
``logs:<node_id>``
    The logs of one Kraken node per log level. ``logs`` (without a node id) means the logs of every node, e.g. after
    the MQTT listener was replaced.

The listeners only take note of the change; they read the new state themselves, so a burst of changes can be sent as
one message. Everything runs on the event loop of the ASGI server, like the hub and the MQTT listener.
"""

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

STATUS = "status"
DEVICES = "devices"
CHANNELS = "channels"
DATA_DB = "datadb"
CONFIG_DB = "configdb"
SETTINGS = "settings"
PROFILE = "profile"
USERS = "users"
# The logs of one node are the stream LOGS_PREFIX + <node_id>; ALL_LOGS stands for the logs of every node.
LOGS_PREFIX = "logs:"
ALL_LOGS = "logs"

Listener = Callable[[str], None]

_listeners: set[Listener] = set()


def add_listener(listener: Listener) -> None:
    """
    Call ``listener(stream)`` for every change from now on.

    Parameters
    ----------
    listener: callable
        Called with the name of the stream that changed. It must not block and should not raise.
    """
    _listeners.add(listener)


def remove_listener(listener: Listener) -> None:
    """
    Stop calling a listener. Removing an unknown listener is a no-op.

    Parameters
    ----------
    listener: callable
        A listener passed to :func:`add_listener`.
    """
    _listeners.discard(listener)


def notify(stream: str) -> None:
    """
    Tell the listeners that a stream changed. A failing listener is logged and does not affect the others or the
    caller, e.g. the MQTT listener.

    Parameters
    ----------
    stream: str
        The name of the stream, see the module docstring.
    """
    for listener in list(_listeners):
        try:
            listener(stream)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("A listener of the live state changes failed.")


def logs_stream(node_id: str) -> str:
    """
    Parameters
    ----------
    node_id: str
        The id of a Kraken node (a normalized UUID).

    Returns
    -------
    str
        The name of the stream of the logs of the node.
    """
    return f"{LOGS_PREFIX}{node_id}"
