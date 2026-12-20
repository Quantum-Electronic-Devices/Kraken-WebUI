"""
Watch the configuration database for changes and publish them to the change hub (see :mod:`configdb.changes`).

The watcher opens a MongoDB change stream on the database (``watch()`` with ``full_document="updateLookup"``), limited
to the collections of :data:`configdb.schema.COLLECTIONS`, and turns every insert, update, replace and delete into a
``change`` event. So every change shows up, whether it was made by this or another process of the web interface, by
the daemon or with mongosh.

The watcher keeps the resume token of the last event. If the stream is lost, e.g. because the database is restarted,
it reconnects with exponential backoff and resumes after the last event, so that no change is missed. If the stream
cannot be resumed (the token is too old or invalid), it starts a new stream and publishes a ``reset`` event, telling
the clients to reload. While the stream is not open, the status is ``{"live": false, "reason": "..."}``.

Change streams need a replica set. With a standalone MongoDB the watcher reports ``live: false`` and enables the
publishing of the writes made through this process instead (see :func:`configdb.changes.publish_local_change`), so
that the windows served by this process stay in sync. It checks again every ``UNSUPPORTED_RETRY_INTERVAL`` seconds,
in case the server has been converted to a replica set. With change streams, the writes of this process are only
published by the watcher, so that they are not published twice.

The watcher is started lazily by :func:`ensure_watcher_started` from the event loop of the ASGI server, when the first
client opens the stream. There is one watcher per process. After the database settings have been changed,
:func:`restart_watcher` connects with the new settings.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

import pymongo
import pymongo.errors
from bson import Timestamp

from core.subscription import cancel_task
from service import effective
from service.mongo_errors import error_message

from .changes import (
    ChangeHub,
    awriter_label,
    change_event,
    get_change_hub,
    lookup_writer,
    reset_event,
    status_event,
)
from .repository import ConfigRepository, client_options, from_bson
from .schema import COLLECTIONS

logger = logging.getLogger(__name__)

RECONNECT_INTERVAL_MIN = 1.0
RECONNECT_INTERVAL_MAX = 30.0
# The time in seconds before checking again whether a standalone MongoDB supports change streams now.
UNSUPPORTED_RETRY_INTERVAL = 60.0

# The error code of MongoDB if change streams are used on a standalone server.
NOT_A_REPLICA_SET_CODE = 40573
NOT_A_REPLICA_SET_MESSAGE = "only supported on replica sets"
NOT_A_REPLICA_SET_REASON = "The configuration database is not a replica set, so it does not support change streams."
UNREACHABLE_REASON = "The configuration database is unreachable."
# The error codes of MongoDB if a change stream cannot be resumed: InvalidResumeToken, ChangeStreamFatalError,
# ChangeStreamHistoryLost and the code used by MongoDB 4.0 if the resume point is no longer in the oplog.
RESUME_FAILED_CODES = frozenset({260, 280, 286, 40576})

# The change stream operations mapped to the operations of the change events. Other operations are ignored.
OPERATIONS = {"insert": "insert", "update": "update", "replace": "update", "delete": "delete"}
# Operations that remove whole collections. The clients have to reload.
RESET_OPERATIONS = ("drop", "rename", "dropDatabase")


class ChangeStream(Protocol):
    """
    An open change stream, like :class:`pymongo.asynchronous.change_stream.AsyncChangeStream`.

    Attributes
    ----------
    resume_token: Mapping or None
        The token to resume the stream after the last event returned.
    """

    resume_token: Mapping[str, Any] | None

    def __aiter__(self) -> ChangeStream:
        """Iterate over the change events."""

    async def __anext__(self) -> Mapping[str, Any]:
        """Return the next change event."""

    async def close(self) -> None:
        """Close the stream."""


class ChangeSource(Protocol):
    """Opens change streams of the configuration database, see :class:`MongoChangeSource`."""

    async def open(self, resume_token: Mapping[str, Any] | None) -> ChangeStream:
        """Open a change stream, resuming after the given token if it is not None."""

    async def close(self) -> None:
        """Release the connections."""


def is_not_a_replica_set(exc: BaseException) -> bool:
    """
    Test whether an error means that the server does not support change streams.

    Parameters
    ----------
    exc: BaseException
        The error raised when opening a change stream.

    Returns
    -------
    bool
        True if the error is an :class:`pymongo.errors.OperationFailure` with the code 40573 or the message
        "The $changeStream stage is only supported on replica sets".
    """
    return isinstance(exc, pymongo.errors.OperationFailure) and (
        exc.code == NOT_A_REPLICA_SET_CODE or NOT_A_REPLICA_SET_MESSAGE in str(exc)
    )


class MongoChangeSource:
    """
    Open change streams with an async MongoDB client.

    Parameters
    ----------
    host: str
        The host or MongoDB URI.
    database: str
        The name of the database.
    options: Mapping
        The options of the client, see :func:`configdb.repository.client_options`.
    client_factory: callable or None, default=None
        Creates the client. Defaults to :class:`pymongo.AsyncMongoClient`. Replaced by tests.
    """

    def __init__(
        self,
        host: str,
        database: str,
        options: Mapping[str, Any],
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.database = database
        self.options = dict(options)
        self._client_factory = client_factory or pymongo.AsyncMongoClient
        self._client: Any = None

    @staticmethod
    def pipeline(collections: Sequence[str]) -> list[dict[str, Any]]:
        """
        Return the aggregation pipeline of the change stream.

        Parameters
        ----------
        collections: sequence of str
            The names of the collections to watch.

        Returns
        -------
        list of dict
            A ``$match`` stage that passes the events of these collections and the events of the whole database.
        """
        return [
            {
                "$match": {
                    "$or": [
                        {"ns.coll": {"$in": list(collections)}},
                        {"operationType": {"$in": ["dropDatabase", "invalidate"]}},
                    ]
                }
            }
        ]

    async def open(self, resume_token: Mapping[str, Any] | None) -> ChangeStream:
        """
        Open a change stream on the database. The client is created on first use and then reused.

        Parameters
        ----------
        resume_token: Mapping or None
            Resume after this token. None to start with the next change.

        Returns
        -------
        ChangeStream
            The open stream.

        Raises
        ------
        pymongo.errors.PyMongoError
            If the server cannot be reached, the URI is invalid, the token cannot be used or the server does not
            support change streams.
        """
        if self._client is None:
            self._client = self._client_factory(self.host, **self.options)
        collections = [spec.collection for spec in COLLECTIONS.values()]
        stream: ChangeStream = await self._client[self.database].watch(
            self.pipeline(collections), full_document="updateLookup", resume_after=resume_token
        )
        return stream

    async def close(self) -> None:
        """Close the client, if it was created."""
        client, self._client = self._client, None
        if client is not None:
            await client.close()


def change_time(change: Mapping[str, Any]) -> datetime | None:
    """
    Return the time of a change.

    Parameters
    ----------
    change: Mapping
        The change stream event.

    Returns
    -------
    datetime or None
        The ``wallTime`` (MongoDB 6 and later) or the ``clusterTime``. None if neither is known.
    """
    wall_time = change.get("wallTime")
    if isinstance(wall_time, datetime):
        return wall_time
    cluster_time = change.get("clusterTime")
    if isinstance(cluster_time, Timestamp):
        return cluster_time.as_datetime()
    return None


class ChangeStreamWatcher:
    """
    Watch the configuration database and publish the changes to the hub, see the module docstring.

    Parameters
    ----------
    hub: ChangeHub
        The hub the events are published to.
    source: ChangeSource
        Opens the change streams. Tests pass a fake.
    """

    def __init__(self, hub: ChangeHub, source: ChangeSource) -> None:
        self.hub = hub
        self.source = source
        self.resume_token: Mapping[str, Any] | None = None
        self._slugs = {spec.collection: spec.slug for spec in COLLECTIONS.values()}
        self._task: asyncio.Task[None] | None = None
        self._opened = False

    @classmethod
    def from_settings(cls, hub: ChangeHub) -> ChangeStreamWatcher:
        """
        Create a watcher of the database configured by the effective settings, see
        :func:`service.effective.config_database_settings`.

        Parameters
        ----------
        hub: ChangeHub
            The hub the events are published to.

        Returns
        -------
        ChangeStreamWatcher
            The new watcher, which is not started yet.
        """
        config = effective.config_database_settings()
        return cls(hub, MongoChangeSource(config["host"], config["database"], client_options(config)))

    @property
    def running(self) -> bool:
        """Return True if the watcher task is running."""
        return self._task is not None and not self._task.done()

    def start(self) -> asyncio.Task[None]:
        """
        Start the watcher task on the running event loop. Starting a running watcher is a no-op.

        Returns
        -------
        asyncio.Task
            The watcher task.
        """
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(), name="configdb-change-watcher")
        return self._task

    async def stop(self) -> None:
        """Stop the watcher, wait until the task has finished and close the connections."""
        task, self._task = self._task, None
        await cancel_task(task)
        self.hub.set_local_publishing(None)
        await self.source.close()

    async def handle_change(self, change: Mapping[str, Any]) -> None:
        """
        Publish a change stream event to the hub, if it concerns a collection of the configuration.

        Parameters
        ----------
        change: Mapping
            The change stream event.
        """
        operation = change.get("operationType")
        slug = self._slugs.get(change.get("ns", {}).get("coll"))
        if operation in RESET_OPERATIONS:
            renamed_to = self._slugs.get(change.get("to", {}).get("coll"))
            if operation == "dropDatabase" or slug is not None or renamed_to is not None:
                self.hub.publish(reset_event())
            return
        if slug is None or operation not in OPERATIONS:
            return
        doc_id = str(from_bson(change["documentKey"]["_id"]))
        document: dict[str, Any] | None = None
        if operation != "delete":
            full_document = change.get("fullDocument")
            if full_document is None:  # Deleted before the lookup. The delete event follows.
                return
            document = ConfigRepository.read_document(slug, full_document)
        revision = document["_revision"] if document is not None else None
        writer = lookup_writer(slug, doc_id, revision)
        user = await awriter_label(writer)
        self.hub.publish(
            change_event(OPERATIONS[operation], slug, doc_id, document, user, writer=writer, time=change_time(change))
        )

    async def _watch(self, missed: bool) -> None:
        """
        Open a change stream and publish the changes until the stream ends.

        Parameters
        ----------
        missed: bool
            True if events may have been missed since the last stream. A ``reset`` is published if the new stream
            does not resume the last one.
        """
        resumed = self.resume_token is not None
        stream = await self.source.open(self.resume_token)
        self._opened = True
        try:
            self.resume_token = stream.resume_token
            self.hub.set_local_publishing(None)
            self.hub.publish(status_event(True))
            if missed and not resumed:
                self.hub.publish(reset_event())
            logger.info("Watching the configuration database for changes%s.", " (resumed)" if resumed else "")
            async for change in stream:
                await self.handle_change(change)
                self.resume_token = stream.resume_token
        finally:
            await stream.close()

    def _set_unsupported(self) -> None:
        """Report that change streams are not supported and publish the writes of this process instead."""
        if self.hub.status != status_event(False, NOT_A_REPLICA_SET_REASON):
            logger.warning("%s Only changes made through this process are shown live.", NOT_A_REPLICA_SET_REASON)
        self.hub.set_local_publishing(asyncio.get_running_loop())
        self.hub.publish(status_event(False, NOT_A_REPLICA_SET_REASON))

    def _set_error(self, reason: str, exc: BaseException | None = None) -> None:
        """
        Report that the stream is not open.

        Parameters
        ----------
        reason: str
            The short reason shown to the users. The status is only published, and the error only logged, if the
            reason changed, so it should not contain details that change with every attempt.
        exc: BaseException or None, default=None
            The error, which is logged without the response of the server and without passwords, see
            :func:`service.mongo_errors.error_message`.
        """
        if self.hub.status != status_event(False, reason):
            logger.error(
                "Watching the configuration database: %s Retrying.%s",
                reason,
                f" ({error_message(exc)})" if exc else "",
            )
        self.hub.set_local_publishing(None)
        self.hub.publish(status_event(False, reason))

    async def run(self) -> None:  # pylint: disable=too-many-branches
        """Watch the database forever, reconnecting with exponential backoff. Cancel the task to stop."""
        backoff = 0.0
        missed = False  # True after the first attempt: events may have been missed
        while True:
            if backoff:
                await asyncio.sleep(backoff)
            self._opened = False
            try:
                await self._watch(missed)
            except pymongo.errors.OperationFailure as exc:
                if is_not_a_replica_set(exc):
                    self._set_unsupported()
                    backoff, missed = UNSUPPORTED_RETRY_INTERVAL, True
                    continue
                if self.resume_token is not None and not self._opened and exc.code in RESUME_FAILED_CODES:
                    # The token cannot be used, e.g. because the oplog no longer contains it. Start a new stream.
                    logger.warning("Cannot resume the change stream (%s). Starting a new one.", error_message(exc))
                    self.resume_token = None
                    backoff, missed = 0.0, True
                    continue
                self._set_error(f"The change stream failed (error code {exc.code}).", exc)
            except pymongo.errors.ConnectionFailure as exc:
                self._set_error(UNREACHABLE_REASON, exc)
            except pymongo.errors.PyMongoError as exc:
                self._set_error(f"The configuration database returned an error ({type(exc).__name__}).", exc)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # Keep the watcher alive whatever happens.
                logger.exception("Unexpected error of the configuration database watcher.")
                self._set_error(f"Unexpected error ({type(exc).__name__}).", exc)
            else:
                self._set_error("The change stream was closed.")
            missed = True
            if self._opened:
                backoff = 0.0  # The stream was fine, so start over with the minimum backoff.
            backoff = min(max(backoff * 2, RECONNECT_INTERVAL_MIN), RECONNECT_INTERVAL_MAX)


_watcher: ChangeStreamWatcher | None = None  # pylint: disable=invalid-name
_watcher_loop: asyncio.AbstractEventLoop | None = None  # pylint: disable=invalid-name
_watcher_lock = threading.Lock()

# Creates the watcher. Replaced by tests.
watcher_factory: Callable[[ChangeHub], ChangeStreamWatcher] = ChangeStreamWatcher.from_settings


def ensure_watcher_started() -> ChangeStreamWatcher:
    """
    Start the watcher of this process on the running event loop, unless it is already running.

    This function does not await anything, so concurrent requests on the same event loop cannot start two watchers.
    If the watcher was started on an event loop that is no longer running, e.g. in tests, a new watcher is started on
    the current loop.

    Returns
    -------
    ChangeStreamWatcher
        The watcher.

    Raises
    ------
    RuntimeError
        If there is no running event loop.
    """
    global _watcher, _watcher_loop  # pylint: disable=global-statement
    loop = asyncio.get_running_loop()
    with _watcher_lock:
        if _watcher is not None and _watcher_loop is loop and _watcher.running:
            return _watcher
        watcher = watcher_factory(get_change_hub())
        _watcher, _watcher_loop = watcher, loop
        watcher.start()
        return watcher


async def stop_watcher() -> None:
    """Stop the watcher of this process. Used by tests, :func:`restart_watcher` and on shutdown (core.lifespan)."""
    global _watcher, _watcher_loop  # pylint: disable=global-statement
    with _watcher_lock:
        watcher, _watcher, _watcher_loop = _watcher, None, None
    if watcher is not None:
        await watcher.stop()


async def restart_watcher() -> ChangeStreamWatcher | None:
    """
    Apply changed database settings: stop the watcher of this process and start a new one with the current settings.

    If the watcher has not been started yet, it is not started here either; the next stream request starts it with
    the new settings. Otherwise a ``reset`` event is published, because the clients may now show the documents of
    another database. Must be called on the event loop the watcher should run on, i.e. that of the ASGI server.

    Returns
    -------
    ChangeStreamWatcher or None
        The new watcher, or None if none was started.
    """
    with _watcher_lock:
        was_started = _watcher is not None
    await stop_watcher()
    if not was_started:
        return None
    watcher = ensure_watcher_started()
    get_change_hub().publish(reset_event())
    return watcher
