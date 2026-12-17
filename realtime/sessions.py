"""
End the Server-Sent Events streams whose session ends.

A stream (the live data, see :mod:`realtime.views`, and the changes of the configuration database, see
:mod:`configdb.views`) is authenticated once, when it is opened, and then never ends by itself, while the JSON API
checks the session with every request. Like the WebSocket connections (see :mod:`realtime.consumers`), a stream
therefore ends when its session does: on logout, when the session expires, or when the user is changed, e.g.
deactivated, deleted or given a new password. Nothing is polled: the session is checked again when it expires and when
a signal reports the logout or the change of the user (see :mod:`realtime.signals`).
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from channels.auth import get_user
from channels.db import database_sync_to_async
from django.utils import timezone

from realtime import consumers

# The session of a stream: the primary key of its user and the key of the session.
StreamSession = tuple[Any, str | None]

# The open streams, by their watches. Signal handlers may run in other threads.
_watches: set[SessionWatch] = set()
_watches_lock = threading.Lock()


class SessionWatch:
    """
    Ends one stream when its session is no longer valid for its user. Created on the event loop of the stream.

    Parameters
    ----------
    user_pk: Any
        The primary key of the user who opened the stream.
    session_key: str or None
        The key of the session of the request.
    end: callable
        Ends the stream, e.g. closes its subscription. Called on the event loop, at most once.
    """

    def __init__(self, user_pk: Any, session_key: str | None, end: Callable[[], None]) -> None:
        self.user_pk = user_pk
        self.session_key = session_key
        self._end = end
        self._loop = asyncio.get_running_loop()
        self._timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopped = False

    def start(self) -> None:
        """Watch the session: check it now, so that the check at its expiry is scheduled."""
        with _watches_lock:
            _watches.add(self)
        self._spawn_check()

    def stop(self) -> None:
        """Stop watching, e.g. because the browser closed the stream."""
        self._stopped = True
        with _watches_lock:
            _watches.discard(self)
        if self._timer is not None:
            self._timer.cancel()
        for task in list(self._tasks):
            task.cancel()

    def end(self) -> None:
        """End the stream, unless it is over already."""
        if not self._stopped:
            self.stop()
            self._end()

    def call_soon_threadsafe(self, callback: Callable[[], None]) -> None:
        """Call a function on the event loop of the stream, from any thread."""
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(callback)

    def check_soon(self) -> None:
        """Check the session again on the event loop of the stream, from any thread."""
        self.call_soon_threadsafe(self._spawn_check)

    def _spawn_check(self) -> None:
        if not self._stopped:
            task = self._loop.create_task(self.check())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def check(self) -> None:
        """Load the session again: end the stream if it is no longer valid for the user, else check it at its expiry."""
        user = await get_user({"session": consumers.checked_session(self.session_key)})
        if not user.is_authenticated or user.pk != self.user_pk:
            self.end()
            return
        expiry = await database_sync_to_async(consumers.session_expiry)(consumers.checked_session(self.session_key))
        delay = 0.0 if expiry is None else (expiry - timezone.now()).total_seconds()
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self._loop.call_later(max(delay, 0.0) + consumers.SESSION_CHECK_DELAY, self._spawn_check)


@contextmanager
def watch_session(session: StreamSession | None, end: Callable[[], None]) -> Iterator[None]:
    """
    Call `end` when the session of a stream ends, until the context is left. Used on the event loop of the stream.

    Parameters
    ----------
    session: tuple or None
        The primary key of the user and the key of the session of the request. Nothing is watched if None.
    end: callable
        Ends the stream, e.g. closes its subscription.
    """
    if session is None:
        yield
        return
    watch = SessionWatch(*session, end)
    watch.start()
    try:
        yield
    finally:
        watch.stop()


def check_user_streams(user_pk: Any, session_key: str | None = None) -> None:
    """
    Check the sessions of the streams of a user again and end those that are no longer valid. Thread-safe.

    Parameters
    ----------
    user_pk: Any
        The primary key of the user.
    session_key: str or None, default=None
        If given, the streams of this session are ended without a check, e.g. because the user logs out.
    """
    with _watches_lock:
        watches = [watch for watch in _watches if watch.user_pk == user_pk]
    for watch in watches:
        if session_key is not None and watch.session_key == session_key:
            watch.call_soon_threadsafe(watch.end)
        else:
            watch.check_soon()
