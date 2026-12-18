"""
The in-process hub that distributes the changes of the configuration database to the browsers.

The change stream watcher (see :mod:`configdb.watcher`) publishes every change of a document to the hub, which fans it
out to all subscribers, typically one per page that follows the changes (the stream ``config-changes`` of its
WebSocket, see :mod:`realtime.consumers`). There are three kinds of events, see :class:`StreamEvent`:

``status``
    ``{"live": true}`` while the watcher receives the changes from MongoDB, otherwise ``{"live": false, "reason":
    "..."}``.
``change``
    A document was inserted, updated (or replaced) or deleted, see :func:`change_event`.
``reset``
    Events may have been missed, e.g. because the watcher could not resume after an outage. Clients reload everything.

Each subscriber has a bounded buffer. If a subscriber cannot keep up, its buffer is discarded and it receives a
``reset`` event instead, so publishing never blocks and a slow subscriber can never stall the watcher.

The hub also remembers which user of the web interface wrote which revision of a document (see
:func:`remember_writer`), so that the events can name the user. If MongoDB does not support change streams (a
standalone server instead of a replica set), the watcher enables the publishing of the writes made by this process
(see :func:`publish_local_change`), so that the windows served by this process still stay in sync.

The hub is not thread-safe. It must only be used from the event loop that runs the ASGI application. The functions
:func:`remember_writer`, :func:`lookup_writer` and :func:`publish_local_change` can be called from any thread.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.subscription import BufferedSubscription

# The number of events buffered per subscriber. If the buffer overflows, the subscriber gets a reset event.
DEFAULT_QUEUE_SIZE = 1000
# The number of (document, revision) -> user entries remembered.
WRITER_HISTORY_SIZE = 1000

STATUS = "status"
CHANGE = "change"
RESET = "reset"


@dataclass(frozen=True)
class StreamEvent:
    """
    An event of the configuration database stream.

    Parameters
    ----------
    name: str
        The type of the event: ``status``, ``change`` or ``reset``.
    data: dict
        The JSON-encodable payload.
    """

    name: str
    data: dict[str, Any]


def format_time(value: datetime) -> str:
    """
    Format a timestamp like JavaScript's ``Date.toISOString()``.

    Parameters
    ----------
    value: datetime
        The timestamp. Naive timestamps are taken as UTC.

    Returns
    -------
    str
        The UTC timestamp in ISO 8601 format with milliseconds, e.g. ``2026-12-04T10:32:07.123Z``.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def status_event(live: bool, reason: str | None = None) -> StreamEvent:
    """
    Create a ``status`` event.

    Parameters
    ----------
    live: bool
        True if the changes are received from MongoDB.
    reason: str or None, default=None
        Why the changes are not received. Ignored if ``live`` is True.

    Returns
    -------
    StreamEvent
        The event with the data ``{"live": true}`` or ``{"live": false, "reason": "..."}``.
    """
    return StreamEvent(STATUS, {"live": True} if live else {"live": False, "reason": reason or ""})


def reset_event() -> StreamEvent:
    """Create a ``reset`` event, telling the clients to reload all documents."""
    return StreamEvent(RESET, {})


def change_event(  # pylint: disable=too-many-arguments
    operation: str,
    slug: str,
    doc_id: str,
    document: dict[str, Any] | None,
    user: str | None,
    *,
    time: datetime | None = None,
) -> StreamEvent:
    """
    Create a ``change`` event.

    Parameters
    ----------
    operation: str
        ``insert``, ``update`` or ``delete``.
    slug: str
        The slug of the collection, see :data:`configdb.schema.COLLECTIONS`.
    doc_id: str
        The id of the document.
    document: dict or None
        The document as returned by the API, including ``_revision``. None if the document was deleted.
    user: str or None
        The user of the web interface who made the change. None if unknown, e.g. a change made with mongosh.
    time: datetime or None, default=None
        The time of the change. Defaults to now.

    Returns
    -------
    StreamEvent
        The event with the keys ``op``, ``slug``, ``id``, ``document``, ``revision``, ``user`` and ``time``.
    """
    return StreamEvent(
        CHANGE,
        {
            "op": operation,
            "slug": slug,
            "id": doc_id,
            "document": document,
            "revision": document["_revision"] if document is not None else None,
            "user": user,
            "time": format_time(time or datetime.now(UTC)),
        },
    )


class Subscription(BufferedSubscription[StreamEvent]):
    """
    The receiving end of a hub subscription. Create it with :meth:`ChangeHub.subscribe`.

    The events are consumed with :meth:`wait` and :meth:`drain`. The subscription should be closed when it is no longer
    needed, either explicitly using :meth:`close` or by using it as a context manager.

    Parameters
    ----------
    hub: ChangeHub
        The hub this subscription belongs to.
    maxsize: int
        The maximum number of buffered events. If the buffer overflows, it is replaced by a ``reset`` event.
    """

    def __init__(self, hub: ChangeHub, maxsize: int) -> None:
        super().__init__(hub)
        self._change_hub = hub
        self._maxsize = maxsize

    def put(self, event: StreamEvent) -> None:
        """
        Add an event to the buffer without blocking.

        If the buffer is full, it is discarded and replaced by a ``reset`` event and the current ``status``, because
        the client has missed events and must reload.

        Parameters
        ----------
        event: StreamEvent
            The event to add.
        """
        if len(self._buffer) >= self._maxsize:
            self._buffer.clear()
            self._buffer.append(reset_event())
            if self._change_hub.status is not None:
                self._buffer.append(self._change_hub.status)
        self._append(event)


class ChangeHub:
    """
    Distribute the events of the configuration database to subscribers.

    Parameters
    ----------
    queue_size: int, default=DEFAULT_QUEUE_SIZE
        The size of the buffer of each subscriber.
    """

    def __init__(self, queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        if queue_size < 1:
            raise ValueError("The queue size must be positive.")
        self.queue_size = queue_size
        self._subscriptions: set[Subscription] = set()
        # The last status event, None until the watcher has connected for the first time.
        self.status: StreamEvent | None = None
        # {"at": time, "user": user} of the last change event, None until the first change.
        self.last_change: dict[str, Any] | None = None
        # The event loop the writes of this process are published on, if they are published at all.
        self._local_loop: asyncio.AbstractEventLoop | None = None
        self._local_lock = threading.Lock()

    @property
    def subscriber_count(self) -> int:
        """Return the number of active subscriptions."""
        return len(self._subscriptions)

    def publish(self, event: StreamEvent) -> None:
        """
        Hand an event to all subscribers. This never blocks.

        A ``status`` event is only published if it differs from the current status. The time and user of a
        ``change`` event are kept as :attr:`last_change`.

        Parameters
        ----------
        event: StreamEvent
            The event.
        """
        if event.name == STATUS:
            if event == self.status:
                return
            self.status = event
        elif event.name == CHANGE:
            self.last_change = {"at": event.data["time"], "user": event.data["user"]}
        for subscription in self._subscriptions:
            subscription.put(event)

    def subscribe(self, maxsize: int | None = None) -> Subscription:
        """
        Register a new subscriber.

        Parameters
        ----------
        maxsize: int or None, default=None
            The size of the subscriber buffer. Defaults to the queue size of the hub.

        Returns
        -------
        Subscription
            The new subscription. It must be closed when it is no longer needed.
        """
        subscription = Subscription(self, maxsize or self.queue_size)
        self._subscriptions.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        """
        Remove a subscriber. Removing an unknown subscriber is a no-op.

        Parameters
        ----------
        subscription: Subscription
            The subscription to remove.
        """
        self._subscriptions.discard(subscription)

    def set_local_publishing(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """
        Enable or disable the publishing of the writes of this process, see :meth:`publish_threadsafe`.

        Parameters
        ----------
        loop: asyncio.AbstractEventLoop or None
            The event loop of the hub to publish the writes on, or None to disable the publishing.
        """
        with self._local_lock:
            self._local_loop = loop

    @property
    def publishes_local_changes(self) -> bool:
        """Return True if the writes of this process are published."""
        with self._local_lock:
            return self._local_loop is not None

    def publish_local(self, event: StreamEvent) -> bool:
        """
        Publish an event caused by a write of this process, if local publishing is enabled. Thread-safe.

        Parameters
        ----------
        event: StreamEvent
            The event.

        Returns
        -------
        bool
            True if the event was scheduled for publishing.
        """
        with self._local_lock:
            loop = self._local_loop
        if loop is None:
            return False
        try:
            loop.call_soon_threadsafe(self.publish, event)
        except RuntimeError:  # The loop is closed
            return False
        return True

    def close(self) -> None:
        """Close all subscriptions."""
        for subscription in list(self._subscriptions):
            subscription.close()


class WriterRegistry:
    """
    Remember which user wrote which revision of a document through the web interface. Thread-safe.

    Parameters
    ----------
    size: int, default=WRITER_HISTORY_SIZE
        The number of entries kept. The oldest entries are forgotten first.
    """

    def __init__(self, size: int = WRITER_HISTORY_SIZE) -> None:
        self.size = size
        self._entries: OrderedDict[tuple[str, str, str | None], str] = OrderedDict()
        self._lock = threading.Lock()

    def remember(self, slug: str, doc_id: str, revision: str | None, user: str) -> str | None:
        """
        Remember the user who wrote a revision.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: str
            The id of the document.
        revision: str or None
            The revision written, None for a deletion.
        user: str
            The username.

        Returns
        -------
        str or None
            The user remembered before for this revision, or None. Pass it to :meth:`restore` if the write fails.
        """
        key = (slug, str(doc_id), revision)
        with self._lock:
            previous = self._entries.get(key)
            self._entries[key] = user
            self._entries.move_to_end(key)
            while len(self._entries) > self.size:
                self._entries.popitem(last=False)
        return previous

    def lookup(self, slug: str, doc_id: str, revision: str | None) -> str | None:
        """
        Return the user who wrote a revision.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: str
            The id of the document.
        revision: str or None
            The revision, None for a deletion.

        Returns
        -------
        str or None
            The username, or None if the revision was not written through the web interface of this process.
        """
        with self._lock:
            return self._entries.get((slug, str(doc_id), revision))

    def restore(self, slug: str, doc_id: str, revision: str | None, user: str, previous: str | None) -> None:
        """
        Undo :meth:`remember` for a write that failed: the entry is set back to the user remembered before, or removed
        if there was none. Nothing is changed if another user wrote the revision meanwhile.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: str
            The id of the document.
        revision: str or None
            The revision, None for a deletion.
        user: str
            The username that was remembered for the write.
        previous: str or None
            The value returned by :meth:`remember`.
        """
        key = (slug, str(doc_id), revision)
        with self._lock:
            if self._entries.get(key) != user:
                return
            if previous is None:
                del self._entries[key]
            else:
                self._entries[key] = previous

    def clear(self) -> None:
        """Forget all entries."""
        with self._lock:
            self._entries.clear()


writers = WriterRegistry()

_hub: ChangeHub | None = None  # pylint: disable=invalid-name
_hub_lock = threading.Lock()


def get_change_hub() -> ChangeHub:
    """
    Return the change hub of this process. It is created on first use.

    Returns
    -------
    ChangeHub
        The process-wide hub.
    """
    global _hub  # pylint: disable=global-statement
    with _hub_lock:
        if _hub is None:
            _hub = ChangeHub()
        return _hub


def reset_change_hub() -> None:
    """Close the hub of this process and forget the writers. Used by tests."""
    global _hub  # pylint: disable=global-statement
    with _hub_lock:
        hub, _hub = _hub, None
    if hub is not None:
        hub.close()
    writers.clear()


def remember_writer(slug: str, doc_id: str, revision: str | None, user: str | None) -> str | None:
    """
    Remember the user who writes a revision of a document, see :meth:`WriterRegistry.remember`.

    Parameters
    ----------
    slug: str
        The slug of the collection.
    doc_id: str
        The id of the document.
    revision: str or None
        The revision written, None for a deletion.
    user: str or None
        The username. Nothing is remembered if None.

    Returns
    -------
    str or None
        The user remembered before for this revision, or None. Pass it to :func:`restore_writer` if the write fails.
    """
    if user is None:
        return None
    return writers.remember(slug, doc_id, revision, user)


def restore_writer(slug: str, doc_id: str, revision: str | None, user: str | None, previous: str | None) -> None:
    """
    Undo :func:`remember_writer` for a write that failed, see :meth:`WriterRegistry.restore`.

    A deletion is remembered without a revision, so its entry would otherwise name the user as the one who deleted the
    document, even if it is deleted later by someone else, e.g. outside the web interface. The entry is set back
    instead of removed, so that the user of an earlier deletion of the same document is kept.

    Parameters
    ----------
    slug: str
        The slug of the collection.
    doc_id: str
        The id of the document.
    revision: str or None
        The revision, None for a deletion.
    user: str or None
        The username passed to :func:`remember_writer`. Nothing is done if None.
    previous: str or None
        The value returned by :func:`remember_writer`.
    """
    if user is not None:
        writers.restore(slug, doc_id, revision, user, previous)


def lookup_writer(slug: str, doc_id: str, revision: str | None) -> str | None:
    """
    Return the user who wrote a revision of a document, see :meth:`WriterRegistry.lookup`.

    Parameters
    ----------
    slug: str
        The slug of the collection.
    doc_id: str
        The id of the document.
    revision: str or None
        The revision, None for a deletion.

    Returns
    -------
    str or None
        The username or None if unknown.
    """
    return writers.lookup(slug, doc_id, revision)


def publish_local_change(operation: str, slug: str, doc_id: str, document: dict[str, Any] | None) -> bool:
    """
    Publish a write of this process, if MongoDB does not support change streams. Can be called from any thread.

    With change streams, the watcher publishes all changes, including those of this process, so nothing is done here.

    Parameters
    ----------
    operation: str
        ``insert``, ``update`` or ``delete``.
    slug: str
        The slug of the collection.
    doc_id: str
        The id of the document.
    document: dict or None
        The document as returned by the API, None if deleted.

    Returns
    -------
    bool
        True if the change was published.
    """
    with _hub_lock:
        hub = _hub
    if hub is None:  # Nobody has ever subscribed
        return False
    revision = document["_revision"] if document is not None else None
    return hub.publish_local(change_event(operation, slug, doc_id, document, lookup_writer(slug, doc_id, revision)))


def stream_state() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """
    Return the state of the change stream of this process, for pages rendered with it.

    Returns
    -------
    tuple
        The data of the last ``status`` event and :attr:`ChangeHub.last_change`. Each is None if not known yet, e.g.
        while nobody has subscribed since the start.
    """
    with _hub_lock:
        hub = _hub
    if hub is None:
        return None, None
    return (hub.status.data if hub.status is not None else None), hub.last_change
