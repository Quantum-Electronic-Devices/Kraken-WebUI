"""
Apply changed settings without restarting the web interface.

The web interface runs as a single uvicorn process with one event loop, which holds the MQTT listener and the live
data hub. The settings API view is async, so :func:`apply_settings` runs on that loop:

* The shared MongoDB client is closed; the next request connects with the new settings.
* The history size of the live data hub is changed in place (the oldest points are dropped when shrinking).
* The MQTT listener is stopped and, if it was running, started again with the new settings on the same loop.

With several processes (not supported), only the process that handled the request would apply the change. The other
processes keep their old settings until they are restarted.
"""

from asgiref.sync import sync_to_async

from configdb.repository import reset_repository
from realtime.hub import apply_history_size
from realtime.mqtt import restart_listener


async def apply_settings() -> None:
    """Apply the effective settings to the database client, the live data hub and the MQTT listener."""
    await sync_to_async(reset_repository)()
    apply_history_size()
    await restart_listener()
