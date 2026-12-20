"""
Building blocks of the in-process hubs that fan out events to the pages (the event streams of the WebSocket, see
:mod:`realtime.consumers`).

Used by the live data hub (:mod:`realtime.hub`) and the change hub of the configuration database
(:mod:`configdb.changes`). Like the hubs, these classes are not thread-safe and must only be used from the event loop
that runs the ASGI application.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import deque
from types import TracebackType
from typing import Any, ClassVar, Generic, Protocol, Self, TypeVar

T = TypeVar("T")


class Hub(Protocol):
    """A hub that subscriptions can unregister from."""

    def unsubscribe(self, subscription: Any) -> None:
        """Remove a subscriber."""


class BufferedSubscription(Generic[T]):
    """
    The receiving end of a hub subscription: a buffer of items and a way to wait for them.

    Subclasses add the items with :meth:`_append`. The subscription should be closed when it is no longer needed,
    either explicitly using :meth:`close` or by using it as a context manager.

    Parameters
    ----------
    hub: Hub
        The hub this subscription belongs to.
    maxlen: int or None, default=None
        The maximum length of the buffer. If it is full, appending drops the oldest item. Unbounded if None.
    """

    def __init__(self, hub: Hub, maxlen: int | None = None) -> None:
        self._hub = hub
        self._buffer: deque[T] = deque(maxlen=maxlen)
        self._event = asyncio.Event()
        self.closed = False

    def _append(self, item: T) -> None:
        """Add an item to the buffer and wake up the waiting consumers."""
        self._buffer.append(item)
        self._event.set()

    def __len__(self) -> int:
        """Return the number of buffered items."""
        return len(self._buffer)

    def drain(self) -> list[T]:
        """
        Remove and return all buffered items.

        Returns
        -------
        list
            The buffered items, oldest first.
        """
        items = list(self._buffer)
        self._buffer.clear()
        if not self.closed:
            self._event.clear()
        return items

    async def wait(self, timeout: float | None = None) -> bool:
        """
        Wait until an item is available or the subscription is closed.

        Parameters
        ----------
        timeout: float or None
            The maximum time to wait in seconds. Wait forever if None.

        Returns
        -------
        bool
            False if the timeout expired, otherwise True.
        """
        if self._buffer or self.closed:
            return True
        self._event.clear()
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            return False
        return True

    def close(self) -> None:
        """Unregister from the hub and wake up all waiting consumers. Closing twice is a no-op."""
        if not self.closed:
            self.closed = True
            self._hub.unsubscribe(self)
            self._event.set()

    def __enter__(self) -> Self:
        """Use the subscription as a context manager that closes it on exit."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Close the subscription."""
        self.close()


async def cancel_task(task: asyncio.Task[Any] | None) -> None:
    """
    Cancel a background task and wait until it has finished.

    Parameters
    ----------
    task: asyncio.Task or None
        The task. Nothing is done if it is None or already done.
    """
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


class BackgroundTask(ABC):
    """
    A service that runs as one task of the event loop, e.g. the MQTT listener (:mod:`realtime.mqtt`) and the watcher of
    the configuration database (:mod:`configdb.watcher`). Subclasses implement :meth:`run` and set :attr:`task_name`.
    """

    # The name of the task
    task_name: ClassVar[str]

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    @abstractmethod
    async def run(self) -> None:
        """Do the work of the service forever. Cancelled by :meth:`stop`."""

    @property
    def running(self) -> bool:
        """Return True if the task is running."""
        return self._task is not None and not self._task.done()

    def start(self) -> asyncio.Task[None]:
        """
        Start the task on the running event loop. Starting a running service is a no-op.

        Returns
        -------
        asyncio.Task
            The task.
        """
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(), name=self.task_name)
        return self._task

    async def stop(self) -> None:
        """Stop the service and wait until the task has finished."""
        task, self._task = self._task, None
        await cancel_task(task)
