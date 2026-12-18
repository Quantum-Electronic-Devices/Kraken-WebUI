"""
The ASGI lifespan of the web interface: log the banner when the server starts (:mod:`core.banner`), refuse to start
with an invalid host or number in the environment (:func:`service.effective.environment_errors`), log an error if
sending emails is turned off because their links could point to another server (:func:`service.mail.link_host_error`),
warn if an SMTP server is set without a sender (:func:`service.mail.missing_sender_warning`), and stop the background
services when it shuts down.

The services (the MQTT listener, the watcher of the configuration database, the monitor and the connection pool of
the data database) are started lazily from the event loop of the server, when they are first needed. uvicorn sends
the shutdown after the open connections have ended (it closes the WebSockets of the pages at once, which then
reconnect to the next server), then they are stopped here, so that they disconnect cleanly instead of being cut off
with the process.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from configdb.watcher import stop_watcher
from core.banner import log_banner
from realtime.mqtt import stop_listener
from service.datapool import reset_pool, stop_monitor
from service.effective import environment_errors
from service.mail import link_host_error, missing_sender_warning

logger = logging.getLogger(__name__)

Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


async def _close_pool() -> None:
    """Close the connection pool of the data database. Closing waits for the connections, so not in the loop."""
    await asyncio.to_thread(reset_pool)


# Stopped in this order on shutdown
SERVICES: tuple[tuple[str, Callable[[], Awaitable[None]]], ...] = (
    ("MQTT listener", stop_listener),
    ("configuration database watcher", stop_watcher),
    ("data database monitor", stop_monitor),
    ("data database pool", _close_pool),
)


async def stop_services() -> None:
    """Stop all background services. A service that fails to stop is logged and does not keep the others running."""
    for name, stop in SERVICES:
        try:
            await stop()
        except Exception:  # pylint: disable=broad-exception-caught  # Stop the others in any case
            logger.exception("Failed to stop the %s", name)


async def lifespan(scope: dict[str, Any], receive: Receive, send: Send) -> None:  # pylint: disable=unused-argument
    """The ASGI application of the ``lifespan`` scope."""
    while True:
        message = await receive()
        if message["type"] == "lifespan.startup":
            log_banner()
            errors = await asyncio.to_thread(environment_errors)
            if errors:
                for variable, error in errors.items():
                    logger.critical("Cannot start Kraken-WebUI: %s is invalid: %s", variable, error)
                await send({"type": "lifespan.startup.failed", "message": "Invalid " + ", ".join(errors)})
                return
            # Not a reason to refuse to start: no email is sent while the links are unsafe, see service.mail
            if link_error := await asyncio.to_thread(link_host_error):
                logger.error("%s", link_error)
            if sender_warning := await asyncio.to_thread(missing_sender_warning):
                logger.warning("%s", sender_warning)
            await send({"type": "lifespan.startup.complete"})
        elif message["type"] == "lifespan.shutdown":
            await stop_services()
            await send({"type": "lifespan.shutdown.complete"})
            return
