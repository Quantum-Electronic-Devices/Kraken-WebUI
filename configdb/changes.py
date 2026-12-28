"""
The in-process hub that distributes the changes of the configuration database to the browsers.

The change stream watcher (see :mod:`configdb.watcher`) publishes every change of a document to the hub, which fans it
out to all subscribers, typically one per page that follows the changes (the stream ``config-changes`` of its
WebSocket, see :mod:`realtime.consumers`). There are four kinds of events, see :class:`StreamEvent`:

``status``
    ``{"live": true}`` while the watcher receives the changes from MongoDB, otherwise ``{"live": false, "reason":
    "..."}``.
``change``
    A document was inserted, updated (or replaced) or deleted, see :func:`change_event`.
``rows``
    The rows of a sensor in the sensor data database changed, whoever changed them: ``{"id": "<uuid>"}``, or ``{"id":
    null}`` if changes of any sensor may have been missed. Published by the monitor of that database, see
    :mod:`service.datapool`.
``reset``
    Events may have been missed, e.g. because the watcher could not resume after an outage. Clients reload everything.

Each subscriber has a bounded buffer. If a subscriber cannot keep up, its buffer is discarded and it receives a
``reset`` event instead, so publishing never blocks and a slow subscriber can never stall the watcher.

The hub also remembers which user of the web interface wrote which revision of a document (see
:func:`remember_writer`), so that the events can name the user. It remembers the id (UUID) of the user, not the
username: the username is looked up when an event is sent or a page shows the last change (see :func:`writer_label`),
so a user who was renamed since is shown with the new name, and a user who was deleted since as
:data:`DELETED_WRITER`.

If MongoDB does not support change streams (a standalone server instead of a replica set), the watcher enables the
publishing of the writes made by this process (see :func:`publish_local_change`), so that the windows served by this
process still stay in sync.

The hub is not thread-safe. It must only be used from the event loop that runs the ASGI application. The functions
:func:`remember_writer` and :func:`lookup_writer` can be called from any thread, :func:`publish_local_change` and
:func:`writer_label` (they read the database) from any thread but the event loop, which awaits
:func:`awriter_label` instead.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from django.contrib.auth import get_user_model
from django.db.models import QuerySet

from core.subscription import BufferedSubscription

# The number of events buffered per subscriber. If the buffer overflows, the subscriber gets a reset event.
DEFAULT_QUEUE_SIZE = 1000
# The number of (document, revision) -> user entries remembered.
WRITER_HISTORY_SIZE = 1000
# The label of a user of the web interface who wrote a revision and was deleted since, see writer_label()
DELETED_WRITER = "a deleted user"

STATUS = "status"
CHANGE = "change"
ROWS = "rows"
RESET = "reset"


@dataclass(frozen=True)
class StreamEvent:
    """
    An event of the configuration database stream.

    Parameters
    ----------
    name: str
        The type of the event: ``status``, ``change``, ``rows`` or ``reset``.
    data: dict
        The JSON-encodable payload.
    writer: str or None, default=None
        The id of the user of the web interface who made a ``change``, None if unknown. Not sent to the browsers, which
        get the username in ``data["user"]``; kept for :attr:`ChangeHub.last_change`, whose username is looked up again
        when a page shows it.
    """

    name: str
    data: dict[str, Any]
    writer: str | None = field(default=None, compare=False)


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


def rows_event(doc_id: str | None) -> StreamEvent:
    """Create a ``rows`` event for the sensor with the id ``doc_id``, or for every sensor if it is None."""
    return StreamEvent(ROWS, {"id": doc_id})


def change_event(  # pylint: disable=too-many-arguments
    operation: str,
    slug: str,
    doc_id: str,
    document: dict[str, Any] | None,
    user: str | None,
    *,
    writer: str | None = None,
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
        The label of the user of the web interface who made the change (see :func:`writer_label`). None if unknown,
        e.g. a change made with mongosh.
    writer: str or None, default=None
        The id of that user, see :attr:`StreamEvent.writer`.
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
        writer,
    )


class Subscription(BufferedSubscription[StreamEvent]):
    """
    The receiving end of a hub subscription. Create it with :meth:`ChangeHub.subscribe`.

    Consume the events with :meth:`wait` and :meth:`drain`. Close it with :meth:`close` or use it as a context
    manager.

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

        A full buffer is replaced by a ``reset`` event and the current ``status`` first: the client missed events and
        must reload.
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
        # {"at": time, "user": label, "writer": id of the user} of the last change event, None until the first change.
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
        """
        if event.name == STATUS:
            if event == self.status:
                return
            self.status = event
        elif event.name == CHANGE:
            self.last_change = {"at": event.data["time"], "user": event.data["user"], "writer": event.writer}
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
        """
        self._subscriptions.discard(subscription)

    def set_local_publishing(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """
        Enable or disable the publishing of the writes of this process, see :meth:`publish_local`.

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
    Remember which user wrote which revision of a document through the web interface, by the id (UUID) of the user.
    Thread-safe.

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
            The id of the user.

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
            The id of the user, or None if the revision was not written through the web interface of this process.
        """
        with self._lock:
            return self._entries.get((slug, str(doc_id), revision))

    def take(self, slug: str, doc_id: str) -> str | None:
        """
        Return the user who deleted a document and forget the entry: the document may be created again with the same
        id, e.g. by restoring a backup, and be deleted by someone else.

        Parameters
        ----------
        slug: str
            The slug of the collection.
        doc_id: str
            The id of the document.

        Returns
        -------
        str or None
            The id of the user, or None if the document was not deleted through the web interface of this process.
        """
        with self._lock:
            return self._entries.pop((slug, str(doc_id), None), None)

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
            The id of the user that was remembered for the write.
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
        The id of the user (``str(user.pk)``). Nothing is remembered if None.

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
        The id of the user passed to :func:`remember_writer`. Nothing is done if None.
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
        The id of the user or None if unknown. :func:`writer_label` gives the name to show.
    """
    return writers.lookup(slug, doc_id, revision)


def take_deleter(slug: str, doc_id: str) -> str | None:
    """
    Return the user who deleted a document for the event of the deletion and forget the entry, see
    :meth:`WriterRegistry.take`.
    """
    return writers.take(slug, doc_id)


def _usernames(writer: str) -> QuerySet[Any, str]:
    """The username of the user with the id `writer`, as a query, empty if the user does not exist (anymore)."""
    return get_user_model().objects.filter(pk=writer).values_list("username", flat=True)


def writer_label(writer: str | None) -> str | None:
    """
    Return the name to show for the user who wrote a revision: the current username, so that a user who was renamed
    since is shown with the new name. Reads the database: on the event loop, await :func:`awriter_label` instead.

    Parameters
    ----------
    writer: str or None
        The id of the user, see :func:`lookup_writer`.

    Returns
    -------
    str or None
        The username, :data:`DELETED_WRITER` if the user was deleted since, None if `writer` is None (unknown, e.g. a
        change made outside the web interface).
    """
    if writer is None:
        return None
    username = _usernames(writer).first()
    return username if username is not None else DELETED_WRITER


async def awriter_label(writer: str | None) -> str | None:
    """Return :func:`writer_label` of `writer`, reading the database in a thread."""
    if writer is None:
        return None
    username = await _usernames(writer).afirst()
    return username if username is not None else DELETED_WRITER


def publish_local_change(operation: str, slug: str, doc_id: str, document: dict[str, Any] | None) -> bool:
    """
    Publish a write of this process, if MongoDB does not support change streams. Can be called from any thread but
    the event loop: it looks up the username of the writer, see :func:`writer_label`.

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
    if hub is None or not hub.publishes_local_changes:  # Nobody has ever subscribed, or the watcher publishes it
        return False
    revision = document["_revision"] if document is not None else None
    writer = lookup_writer(slug, doc_id, revision) if document is not None else take_deleter(slug, doc_id)
    return hub.publish_local(change_event(operation, slug, doc_id, document, writer_label(writer), writer=writer))


def stream_state() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """
    Return the state of the change stream of this process, for pages rendered with it. Reads the database: not on the
    event loop.

    Returns
    -------
    tuple
        The data of the last ``status`` event and ``{"at": str, "user": str or None}`` of :attr:`ChangeHub.last_change`,
        with the current label of its user (see :func:`writer_label`). Each is None if not known yet, e.g. while nobody
        has subscribed since the start.
    """
    with _hub_lock:
        hub = _hub
    if hub is None:
        return None, None
    status = hub.status.data if hub.status is not None else None
    change = hub.last_change
    if change is None:
        return status, None
    user = writer_label(change["writer"]) if change["writer"] is not None else change["user"]
    return status, {"at": change["at"], "user": user}
