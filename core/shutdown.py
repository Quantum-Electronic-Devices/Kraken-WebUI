"""
End the Server-Sent Events streams as soon as the server is asked to shut down.

The live data and the changes of the configuration database are streamed as Server-Sent Events, which never end by
themselves. On a shutdown, uvicorn waits for the open responses to complete until ``--timeout-graceful-shutdown``
expires, and it only tells the application afterwards (the lifespan shutdown, see :mod:`core.lifespan`). Therefore
the signal handlers of uvicorn are wrapped: on SIGINT or SIGTERM, all subscriptions are closed, which ends the
streams, then the handler of uvicorn starts the shutdown as usual.
The browsers reconnect to the next server by themselves.

uvicorn installs its signal handlers after it has imported the application, so they are wrapped when a stream is
opened, see :func:`install_shutdown_handlers`.
"""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Callable, Iterable
from types import FrameType
from typing import Any

from core.subscription import close_all_subscriptions

SignalHandler = Callable[[int, FrameType | None], Any]

# The signals uvicorn shuts down on
SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def _close_streams() -> None:
    """Close all subscriptions, from the event loop if one is running in this thread."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        close_all_subscriptions()
    else:
        # A signal handler may interrupt the event loop anywhere, so the subscriptions are closed by the loop itself.
        loop.call_soon_threadsafe(close_all_subscriptions)


def _wrap(previous: SignalHandler) -> SignalHandler:
    """Return a signal handler that ends the streams, then calls the previous handler."""

    def handle(signum: int, frame: FrameType | None) -> Any:
        _close_streams()
        return previous(signum, frame)

    handle.wrapped = previous  # type: ignore[attr-defined]
    return handle


def install_shutdown_handlers(signals: Iterable[signal.Signals] = SHUTDOWN_SIGNALS) -> list[signal.Signals]:
    """
    Wrap the handlers of the shutdown signals, so that the streams end at once when the server shuts down.

    Only handlers installed by the server, i.e. Python functions, are wrapped, so that the default behaviour of a
    process without a server, e.g. of the tests, is not changed. Signal handlers can only be installed by the main
    thread. Installing twice is a no-op.

    Parameters
    ----------
    signals: Iterable of signal.Signals
        The signals to handle.

    Returns
    -------
    list of signal.Signals
        The signals, whose handlers were wrapped.
    """
    if threading.current_thread() is not threading.main_thread():
        return []
    wrapped = []
    for sig in signals:
        previous = signal.getsignal(sig)
        if not callable(previous) or previous is signal.default_int_handler or hasattr(previous, "wrapped"):
            continue
        signal.signal(sig, _wrap(previous))
        wrapped.append(sig)
    return wrapped
