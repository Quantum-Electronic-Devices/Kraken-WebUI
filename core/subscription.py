"""
Building blocks of the in-process hubs that fan out events to the pages (the event streams of the WebSocket, see
:mod:`realtime.consumers`).

Used by the live data hub (:mod:`realtime.hub`) and the change hub of the configuration database
(:mod:`configdb.changes`). Like the hubs, these classes are not thread-safe and must only be used from the event loop
that runs the ASGI application.
"""

from __future__ import annotations

import asyncio
import threading
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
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
    A service that runs as one task of the event loop: the MQTT listener (:mod:`realtime.mqtt`), the watcher of the
    configuration database (:mod:`configdb.watcher`) and the monitor of the sensor data database
    (:mod:`service.datapool`). Subclasses implement :meth:`run` and set :attr:`task_name`.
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


class Service(Protocol):
    """What :class:`ProcessService` needs of a service, e.g. a :class:`BackgroundTask`."""

    @property
    def running(self) -> bool:
        """Return True while the service runs."""

    def start(self) -> object:
        """Start the service on the running event loop."""

    async def stop(self) -> None:
        """Stop the service."""


S = TypeVar("S", bound=Service)


class ProcessService(Generic[S]):
    """
    The one instance of a service of this process: started when it is first needed, on the event loop of the server,
    stopped on shutdown and replaced when its settings change. A lock guards the instance against other threads.

    Parameters
    ----------
    create: callable
        Creates the service from the current settings, not started yet.
    """

    def __init__(self, create: Callable[[], S]) -> None:
        self._create = create
        self._current: S | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    @property
    def current(self) -> S | None:
        """The service, running or not. None if it was never started or is stopped."""
        with self._lock:
            return self._current

    def _running_on(self, loop: asyncio.AbstractEventLoop) -> S | None:
        current = self._current
        return current if current is not None and self._loop is loop and current.running else None

    def running_here(self) -> S | None:
        """Return the service if it runs on the running event loop, else None."""
        loop = asyncio.get_running_loop()
        with self._lock:
            return self._running_on(loop)

    def ensure_started(self) -> S:
        """
        Return the service, started on the running event loop (RuntimeError without one) unless it already runs
        there. A service that has ended or runs on another event loop, e.g. in tests, is replaced.

        Nothing is awaited, so concurrent requests on the same event loop cannot start two services.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            if (current := self._running_on(loop)) is not None:
                return current
            service = self._create()
            self._current, self._loop = service, loop
            service.start()
            return service

    async def stop(self) -> None:
        """Stop the service, if any."""
        with self._lock:
            service, self._current, self._loop = self._current, None, None
        if service is not None:
            await service.stop()

    async def restart(self) -> S | None:
        """
        Stop the service and start a new one with the current settings, on the running event loop. A service that
        was never started is not started here either: it starts with the new settings when it is first needed.
        Return the new service, None if none was started.
        """
        was_started = self.current is not None
        await self.stop()
        return self.ensure_started() if was_started else None
