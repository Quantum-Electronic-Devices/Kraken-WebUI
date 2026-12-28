"""
The WebSocket endpoint ``ws/live/``: pushes the live state to the pages instead of letting them poll the JSON API.

Every page opens one connection and subscribes to the streams it shows. Messages are JSON objects.

From the browser::

    {"type": "subscribe", "streams": ["status", "datadb", "configdb", "devices", "channels", "logs:<node_id>"]}
    {"type": "subscribe", "streams": ["profile", "users"]}
    {"type": "subscribe", "streams": ["config-changes"]}
    {"type": "subscribe", "streams": ["data"], "topics": ["sensors/lab1/#", ...]}
    {"type": "unsubscribe", "streams": ["logs:<node_id>"]}

From the server::

    {"type": "hello", "user": <user id>, "time": 1700000000.5}
    {"type": "update", "stream": "status", "data": {...}}
    {"type": "event", "stream": "config-changes", "event": "change", "data": {...}}
    {"type": "error", "message": "...", "stream": "..."}

The ``data`` of an update is the document the JSON API returns for the stream:

``status``, ``devices``, ``channels``, ``logs:<node_id>``
    ``GET /api/live/status/``, ``GET /api/live/devices/``, ``GET /api/live/channels/`` and
    ``GET /api/live/nodes/<node_id>/logs/``.
``datadb``, ``configdb``
    The status of the sensor data database (:func:`service.datapool.make_status`) and of the configuration database
    (:func:`configdb.status.make_status`).
``profile``
    The username, the name and the email address of the user of the connection (:func:`realtime.snapshots.profile`).
``settings``, ``users`` (admins only)
    The last change of the settings (:func:`realtime.snapshots.settings`), and the list of
    ``GET /api/service/users/`` with its last change (:func:`realtime.snapshots.users`).

Only admins get the names of the servers and the texts of the errors in ``status``, ``datadb`` and ``configdb`` (see
:data:`realtime.snapshots.ADMIN_ONLY`); the other users get the state alone.

On subscribe, the current state is sent at once; after that, an update follows whenever the state changes (see
:mod:`realtime.events`), unless it would repeat the last one of its stream. The channels change with every data point,
so they are sent at most once per ``CHANNELS_INTERVAL``; the other streams at most once per ``UPDATE_INTERVAL``, which
merges bursts, e.g. when the nodes announce themselves again. ``error`` messages answer an invalid request; the
connection stays open. A request that names more than ``MAX_REQUEST_STREAMS`` streams is invalid as a whole. The
streams of the admins are refused with an ``error`` to other users, also instead of an update once the user of an open
connection is no admin anymore.

The event streams ``config-changes`` and ``data`` send events as they happen instead of the current state; an event
that was missed, e.g. while the connection was lost, is not sent again, so the pages reload their data after a
reconnect. All logged-in users may subscribe to them.

``config-changes``
    The changes of the configuration database, see :mod:`configdb.changes`: first a ``status`` event
    (``{"live": true}`` or ``{"live": false, "reason": "..."}``), then ``change`` events (``{"op": "insert" | "update" |
    "delete", "slug": ..., "id": ..., "document": {...} | null, "revision": ... | null, "user": ... | null, "time":
    "2026-12-04T10:32:07.123Z"}``), ``rows`` events (``{"id": "<uuid>" | null}``: the rows of this sensor, or of any, in
    the sensor data database changed), ``reset`` events (``{}``: events may have been missed, reload everything) and a
    ``status`` event whenever the status changes.
``data``
    The live data points of the topics matching the MQTT topic filters ``topics`` (all topics if there is none, at
    most ``MAX_TOPIC_FILTERS``), see :mod:`realtime.hub`. The points arriving during ``BATCH_INTERVAL`` are sent as one
    ``data`` event, a list of points (``{"topic": ..., "timestamp": 1700000000.5, "value": 21.5, "unit": "°C", "uuid":
    ..., "sid": 0}``; NaN and +-Infinity are ``null``). If the page cannot keep up, the oldest points are dropped and
    an ``overflow`` event (``{"dropped": 42}``) comes first. Subscribing again replaces the topics. The message of a
    ``data`` event has the server time next to its ``data`` (``"time": 1700000000.5``).

``hello`` is the first message of every connection: the primary key of its user and the server time (Unix seconds).
The pages take the offset of the server clock to the clock of the browser from ``time``, e.g. for the time window of
the live plots, which must not follow the timestamps of the sensors. The session cookie is shared by the
tabs of a browser, so after a logout and a login as another user in one tab, the others reconnect as the new user: they
reload the page when the user is not the one the page was rendered for (see ``static/js/lib/socket.js``).

Anonymous connections are accepted and closed at once with the code ``UNAUTHORIZED`` (4401), the WebSocket counterpart
of the 401 of the JSON API: a browser cannot read the HTTP status of a refused handshake, but it can read the close
code. An open connection is closed the same way when its session ends: on logout, when the session expires, or when
the user is changed, e.g. deactivated, deleted or given a new password (see :func:`check_user_connections`).

A user who must change the password an admin set (see :mod:`service.password_change`) can only subscribe to the
profile (``PASSWORD_CHANGE_STREAMS``). The other streams are refused with an ``error``, also the states the site
header shows: its dots keep the state the page was rendered with. Changing the password gives the session a new key,
so the page opens a new connection, which may then subscribe to all streams.

The handshake must come from a page of the web interface itself (see :mod:`core.origin`), so other web sites cannot
use the session cookie of a logged-in user to read the live data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from typing import Any
from uuid import UUID

from channels.auth import get_user
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import SessionBase
from django.utils import timezone

from configdb import status as config_status
from configdb.changes import STATUS, get_change_hub, status_event
from configdb.repository import ensure_repository
from configdb.watcher import ensure_watcher_started
from realtime import events, snapshots
from realtime.hub import get_hub
from realtime.mqtt import ensure_listener_started
from realtime.topics import parse_topic_filters
from service.datapool import ensure_monitor_started
from service.password_change import MUST_CHANGE_PASSWORD, session_requires_change

logger = logging.getLogger(__name__)

# The close code for a connection without a (valid) session, see the module docstring.
UNAUTHORIZED = 4401
# The minimum time in seconds between two updates of the channels, which change with every data point.
CHANNELS_INTERVAL = 1.0
# The minimum time in seconds between two updates of the other streams.
UPDATE_INTERVAL = 0.1
# The maximum number of streams a connection can subscribe to.
MAX_STREAMS = 32
# The maximum number of streams a request can name: each one is answered, also after the browser is gone.
MAX_REQUEST_STREAMS = 2 * MAX_STREAMS
# The session of a connection is checked again this many seconds after it expires, so that it surely is expired.
SESSION_CHECK_DELAY = 1.0
# The time in seconds data points are collected before they are sent as one event.
BATCH_INTERVAL = 0.2
# The maximum time in seconds a new subscription of the changes waits for the first status of a watcher just started.
STATUS_TIMEOUT = 2.0
# The status sent if the watcher has not reported a status yet.
CONNECTING_REASON = "Connecting to the configuration database."

# The event streams, see the module docstring
CONFIG_CHANGES = "config-changes"
DATA = "data"
EVENT_STREAMS = frozenset({CONFIG_CHANGES, DATA})

FIXED_STREAMS: dict[str, Callable[[], Any]] = {
    events.STATUS: snapshots.status,
    events.DATA_DB: snapshots.data_db,
    events.CONFIG_DB: snapshots.config_db,
    events.DEVICES: snapshots.devices,
    events.CHANNELS: snapshots.channels,
    events.SETTINGS: snapshots.settings,
}
# The streams only admins may subscribe to.
ADMIN_STREAMS = frozenset({events.SETTINGS, events.USERS})
# The streams a user who must change the password may subscribe to: those of the profile page and its header.
PASSWORD_CHANGE_STREAMS = frozenset({events.PROFILE})
# The streams read from the database, called with the user of the connection (see LiveConsumer.data).
DATABASE_STREAMS: dict[str, Callable[[Any], Any]] = {events.PROFILE: snapshots.profile, events.USERS: snapshots.users}


async def watch_config_database(loop: asyncio.AbstractEventLoop) -> None:
    """
    Push the status of the configuration database (see :mod:`configdb.status`) on `loop`, and create the client of the
    shared repository, which reports it, if no request has done so yet.
    """
    config_status.bind_loop(loop)
    await database_sync_to_async(ensure_repository)()


def parse_stream(name: Any) -> str:
    """
    Validate the name of a stream.

    Parameters
    ----------
    name: Any
        The name sent by the browser.

    Returns
    -------
    str
        The name, the node id of a ``logs:`` stream normalized (lower case).

    Raises
    ------
    ValueError
        If there is no such stream.
    """
    if isinstance(name, str):
        if name in FIXED_STREAMS or name in DATABASE_STREAMS or name in EVENT_STREAMS:
            return name
        if name.startswith(events.LOGS_PREFIX):
            try:
                return events.logs_stream(str(UUID(name.removeprefix(events.LOGS_PREFIX))))
            except ValueError:
                pass
    raise ValueError(f"Unknown stream {name!r}.")


def parse_topics(topics: Any) -> tuple[str, ...]:
    """
    Validate the topic filters of a subscription of the stream ``data``.

    Parameters
    ----------
    topics: Any
        The ``topics`` sent by the browser.

    Returns
    -------
    tuple of str
        The unique topic filters; empty for all topics.

    Raises
    ------
    ValueError
        If it is not a list of valid topic filters or there are more than ``MAX_TOPIC_FILTERS``.
    """
    if not isinstance(topics, list) or not all(isinstance(topic, str) for topic in topics):
        raise ValueError("Expected a list of topic filters.")
    return parse_topic_filters(topics)


def snapshot(stream: str) -> Any:
    """
    Parameters
    ----------
    stream: str
        A valid stream name, see :func:`parse_stream`.

    Returns
    -------
    Any
        The current state of the stream, the document of the JSON API.
    """
    if stream in FIXED_STREAMS:
        return FIXED_STREAMS[stream]()
    return snapshots.node_logs(stream.removeprefix(events.LOGS_PREFIX))


def session_expiry(session: SessionBase) -> datetime | None:
    """
    Return when a session expires, None if the session is not in the database (anymore). Reads the database for the
    sessions stored there.
    """
    get_model_class = getattr(session, "get_model_class", None)
    if get_model_class is None:
        # Other session engines do not tell when the stored session expires: the latest possible date.
        return session.get_expiry_date()
    rows = get_model_class().objects.filter(session_key=session.session_key)
    return rows.values_list("expire_date", flat=True).first()


@database_sync_to_async
def is_admin(user_pk: Any) -> bool:
    """
    Return whether the user with the primary key `user_pk` is an admin now. Reads the database, in a thread: await it.
    """
    return get_user_model().objects.filter(pk=user_pk, is_active=True, is_superuser=True).exists()


@dataclass(slots=True)
class _Stream:
    """A stream a connection subscribed to."""

    interval: float
    last_sent: float = -math.inf
    last_message: str | None = None
    timer: asyncio.TimerHandle | None = None


# The open connections, by their consumers. Signal handlers may run in other threads.
_connections: set[LiveConsumer] = set()
_connections_lock = threading.Lock()


class _KeepSession:
    """Mixin of :func:`checked_session`: a connection only reads its session, it never ends it."""

    def flush(self) -> None:
        """Keep the session in the store: an invalid session only closes the connection."""


def checked_session(session_key: str | None) -> SessionBase:
    """
    Return the session with `session_key` for checking it again. ``get_user`` flushes (deletes) a session whose user
    changed the password; a connection must not do that: an HTTP request of the same browser that is still running,
    e.g. the one that set the new password, then fails with ``SessionInterrupted`` when it saves the session. The
    requests end the session themselves.
    """
    engine = import_module(settings.SESSION_ENGINE)
    # The same class name: Django salts the session data with it (SessionBase.key_salt)
    store = type("SessionStore", (_KeepSession, engine.SessionStore), {})
    return store(session_key)


def check_user_connections(user_pk: Any, session_key: str | None = None) -> None:
    """
    Check the sessions of the connections of a user again and close those that are no longer valid. Thread-safe.

    Parameters
    ----------
    user_pk: Any
        The primary key of the user.
    session_key: str or None, default=None
        If given, the connections of this session are closed without a check, e.g. because the user logs out.
    """
    with _connections_lock:
        connections = [consumer for consumer in _connections if consumer.user_pk == user_pk]
    for consumer in connections:
        if session_key is not None and consumer.session_key == session_key:
            consumer.call_threadsafe(consumer.close_unauthorized)
        else:
            consumer.call_threadsafe(consumer.check_session)


def user_profile_changed(user_pk: Any) -> None:
    """
    Send the profile of a changed user to the connections of the user that follow it. Thread-safe.
    """
    with _connections_lock:
        connections = [consumer for consumer in _connections if consumer.user_pk == user_pk]
    for consumer in connections:
        consumer.call_soon_threadsafe(consumer.on_change, events.PROFILE)


def users_changed() -> None:
    """Send the user accounts to the connections that follow them, e.g. after a user was saved. Thread-safe."""
    with _connections_lock:
        connections = list(_connections)
    for consumer in connections:
        consumer.call_soon_threadsafe(consumer.on_change, events.USERS)


class LiveConsumer(AsyncWebsocketConsumer):  # pylint: disable=too-many-instance-attributes
    """One WebSocket connection of a page, see the module docstring."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.user_pk: Any = None
        self.session_key: str | None = None
        self._streams: dict[str, _Stream] = {}
        self._event_streams: dict[str, asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._session_timer: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        # The user must change the password: only PASSWORD_CHANGE_STREAMS, see the module docstring
        self._password_change = False

    # ---- Connection ----

    async def connect(self) -> None:
        """Accept the connection; close it at once with ``UNAUTHORIZED`` without a logged-in user."""
        await self.accept()
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close_unauthorized()
            return
        self.user_pk = user.pk
        self.session_key = self.scope["session"].session_key
        # From the session, once: the flag is only set with a new password, which ends the session (see
        # service.password_change), and cleared with a new password of the user, which gives the session a new key and
        # the page a new connection
        self._password_change = await database_sync_to_async(session_requires_change)(self.scope["session"])
        self._loop = asyncio.get_running_loop()
        # Registered before the hello: a change of the user right after it, e.g. a new password, must find the
        # connection, see check_user_connections
        events.add_listener(self.on_change)
        with _connections_lock:
            _connections.add(self)
        await self.send(text_data=json.dumps({"type": "hello", "user": str(user.pk), "time": time.time()}))
        ensure_listener_started()
        ensure_monitor_started()
        await watch_config_database(self._loop)
        await self.schedule_session_check()

    async def disconnect(self, code: int) -> None:
        """Stop all updates."""
        self._closed = True
        events.remove_listener(self.on_change)
        with _connections_lock:
            _connections.discard(self)
        for stream in self._streams.values():
            if stream.timer is not None:
                stream.timer.cancel()
        self._streams.clear()
        self._event_streams.clear()  # Their tasks are cancelled below
        if self._session_timer is not None:
            self._session_timer.cancel()
        for task in list(self._tasks):
            task.cancel()

    async def close_unauthorized(self) -> None:
        """Close the connection with ``UNAUTHORIZED``: the page asks the user to log in again."""
        if not self._closed:
            self._closed = True
            await self.close(code=UNAUTHORIZED)

    # ---- Session ----

    def call_threadsafe(self, coroutine_function: Callable[[], Any]) -> None:
        """Run `coroutine_function()`, a coroutine function of the consumer, on its event loop, from any thread."""
        self.call_soon_threadsafe(lambda: self._spawn(coroutine_function()))

    def call_soon_threadsafe(self, callback: Callable[..., Any], *args: Any) -> None:
        """Call `callback(*args)` on the event loop of the consumer, from any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(callback, *args)

    async def schedule_session_check(self) -> None:
        """Check the session again when it expires."""
        if self._session_timer is not None:
            self._session_timer.cancel()
        expiry = await database_sync_to_async(session_expiry)(self.scope["session"])
        delay = 0.0 if expiry is None else (expiry - timezone.now()).total_seconds()
        loop = asyncio.get_running_loop()
        self._session_timer = loop.call_later(
            max(delay, 0.0) + SESSION_CHECK_DELAY, lambda: self._spawn(self.check_session())
        )

    async def check_session(self) -> None:
        """Load the session again and close the connection if it is no longer valid for the user."""
        if self._closed:
            return
        user = await get_user({"session": checked_session(self.session_key)})
        if not user.is_authenticated or user.pk != self.user_pk:
            await self.close_unauthorized()
        else:
            await self.schedule_session_check()

    # ---- Messages ----

    async def receive(self, text_data: str | None = None, bytes_data: bytes | None = None) -> None:
        """Handle a subscribe or unsubscribe request."""
        try:
            request = json.loads(text_data or "")
            kind = request["type"]
            names = request["streams"]
            if kind not in ("subscribe", "unsubscribe") or not isinstance(names, list):
                raise ValueError
        except (ValueError, TypeError, KeyError, RecursionError):  # RecursionError: JSON nested too deeply
            await self.send_error("Expected {'type': 'subscribe' or 'unsubscribe', 'streams': [...]}.")
            return
        if len(names) > MAX_REQUEST_STREAMS:
            await self.send_error(f"At most {MAX_REQUEST_STREAMS} streams per request.")
            return
        for name in names:
            try:
                stream = parse_stream(name)
            except ValueError as exc:
                await self.send_error(str(exc), stream=name if isinstance(name, str) else None)
                continue
            if kind == "unsubscribe":
                self.unsubscribe(stream)
            elif stream == DATA:
                try:
                    topic_filters = parse_topics(request.get("topics", []))
                except ValueError as exc:
                    await self.send_error(f"Invalid topic filter: {exc}", stream=DATA)
                    continue
                await self.subscribe(stream, topic_filters)
            else:
                await self.subscribe(stream)

    async def send_error(self, message: str, stream: str | None = None) -> None:
        """Send an ``error`` message."""
        error: dict[str, Any] = {"type": "error", "message": message}
        if stream is not None:
            error["stream"] = stream
        await self.send(text_data=json.dumps(error))

    async def subscribe(self, stream: str, topic_filters: tuple[str, ...] = ()) -> None:
        """
        Subscribe to a stream and send its current state, or start an event stream.

        Parameters
        ----------
        stream: str
            A valid stream name, see :func:`parse_stream`.
        topic_filters: tuple of str, default=()
            The valid topic filters of the stream ``data``; all topics if empty.
        """
        if self._password_change and stream not in PASSWORD_CHANGE_STREAMS:
            await self.send_error(MUST_CHANGE_PASSWORD, stream=stream)
            return
        subscribed = stream in self._streams or stream in self._event_streams
        if not subscribed and len(self._streams) + len(self._event_streams) >= MAX_STREAMS:
            await self.send_error(f"At most {MAX_STREAMS} streams per connection.", stream=stream)
            return
        if stream in EVENT_STREAMS:
            self.unsubscribe(stream)  # Subscribing again starts over, e.g. with other topics
            coroutine = self.follow_data(topic_filters) if stream == DATA else self.follow_changes()
            self._event_streams[stream] = self._spawn(coroutine)
            return
        if not subscribed:
            self._streams[stream] = _Stream(CHANNELS_INTERVAL if stream == events.CHANNELS else UPDATE_INTERVAL)
        await self.push(stream, force=True)  # Refuses the streams of the admins to other users, see allowed()

    async def allowed(self, stream: str) -> bool:
        """
        Check that the user of the connection may (still) follow a stream: the streams of the admins end for a user who
        is no admin anymore. The role is read from the database, because it may change while the connection is open,
        which does not end the session.

        Parameters
        ----------
        stream: str
            A valid stream name, see :func:`parse_stream`.

        Returns
        -------
        bool
            False if the stream is refused: the connection is unsubscribed from it and gets an ``error`` message.
        """
        if stream not in ADMIN_STREAMS or await is_admin(self.user_pk):
            return True
        self.unsubscribe(stream)
        await self.send_error(f"Only admins may subscribe to {stream!r}.", stream=stream)
        return False

    def unsubscribe(self, stream: str) -> None:
        """Stop the updates of a stream. Unsubscribing an unknown stream is a no-op."""
        state = self._streams.pop(stream, None)
        if state is not None and state.timer is not None:
            state.timer.cancel()
        task = self._event_streams.pop(stream, None)
        if task is not None:
            task.cancel()

    # ---- Event streams ----

    async def send_event(self, stream: str, event: str, data: Any, **fields: Any) -> None:
        """
        Send an event of an event stream: `event` is its type, e.g. ``change``, `data` the JSON-encodable payload.

        `fields` are further JSON-encodable fields of the message, e.g. ``time``.
        """
        message = {"type": "event", "stream": stream, "event": event, "data": data, **fields}
        try:
            await self.send(text_data=json.dumps(message, separators=(",", ":"), allow_nan=False))
        except OSError:
            # The browser is gone; the disconnect follows.
            logger.debug("Could not send the event of %s: the connection is closed.", stream)

    async def follow_changes(self) -> None:
        """Send the events of the configuration database, the stream ``config-changes``, until it is unsubscribed."""
        ensure_watcher_started()
        hub = get_change_hub()
        with hub.subscribe() as subscription:
            if hub.status is None:  # The watcher has just been started
                await subscription.wait(STATUS_TIMEOUT)
            last_status = hub.status or status_event(False, CONNECTING_REASON)
            await self.send_event(CONFIG_CHANGES, last_status.name, last_status.data)
            while not subscription.closed:
                await subscription.wait()
                for event in subscription.drain():
                    if event.name == STATUS:
                        if event == last_status:
                            continue
                        last_status = event
                    await self.send_event(CONFIG_CHANGES, event.name, event.data)

    async def follow_data(self, topic_filters: tuple[str, ...]) -> None:
        """
        Send the live data points in batches, the stream ``data``, until it is unsubscribed.

        Parameters
        ----------
        topic_filters: tuple of str
            Valid MQTT topic filters. If empty, all topics are sent.
        """
        ensure_listener_started()
        with get_hub().subscribe(topic_filters) as subscription:
            while not subscription.closed:
                await subscription.wait()
                # Collect the points arriving during the batch interval, so that they are sent as one event.
                await asyncio.sleep(BATCH_INTERVAL)
                dropped = subscription.take_dropped()
                if dropped:
                    await self.send_event(DATA, "overflow", {"dropped": dropped})
                points = subscription.drain()
                if points:
                    await self.send_event(DATA, "data", [point.as_dict() for point in points], time=time.time())

    # ---- Updates ----

    def on_change(self, changed: str) -> None:
        """Schedule an update of the subscribed streams affected by a change, see :mod:`realtime.events`."""
        if changed == events.ALL_LOGS:
            streams = [name for name in self._streams if name.startswith(events.LOGS_PREFIX)]
        else:
            streams = [changed] if changed in self._streams else []
        for name in streams:
            self._schedule(name)

    def _schedule(self, name: str) -> None:
        """Send an update of the stream as soon as its interval allows. A scheduled update covers all changes."""
        stream = self._streams[name]
        if stream.timer is None:
            loop = asyncio.get_running_loop()
            delay = max(0.0, stream.last_sent + stream.interval - loop.time())
            stream.timer = loop.call_later(delay, self._fire, name)

    def _fire(self, name: str) -> None:
        """The timer of a stream expired: send its update."""
        self._streams[name].timer = None
        self._spawn(self.push(name))

    def _spawn(self, coroutine: Any) -> asyncio.Task[None]:
        """Run a coroutine as a task of the connection, cancelled when it closes."""
        task = asyncio.get_running_loop().create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def data(self, name: str) -> Any:
        """
        Parameters
        ----------
        name: str
            A valid stream name, see :func:`parse_stream`.

        Returns
        -------
        Any
            The current state of the stream, for the user of the connection.
        """
        if name in DATABASE_STREAMS:
            return await database_sync_to_async(DATABASE_STREAMS[name])(self.user_pk)
        if name in snapshots.ADMIN_ONLY:
            # The role is read again for every update: it may change while the connection is open, see allowed()
            return snapshots.for_user(name, snapshot(name), await is_admin(self.user_pk))
        return snapshot(name)

    async def push(self, name: str, force: bool = False) -> None:
        """
        Send the current state of a stream.

        Parameters
        ----------
        name: str
            The stream.
        force: bool, default=False
            Send it even if it is the same as the last update, e.g. as the answer to a subscribe request.
        """
        if name not in self._streams or self._closed or not await self.allowed(name):
            return
        data = await self.data(name)
        stream = self._streams.get(name)
        if stream is None or self._closed:
            return  # Unsubscribed or closed while reading the database
        message = json.dumps({"type": "update", "stream": name, "data": data}, allow_nan=False)
        if not force and message == stream.last_message:
            return
        stream.last_message = message
        stream.last_sent = asyncio.get_running_loop().time()
        try:
            await self.send(text_data=message)
        except OSError:
            # The browser is gone; the disconnect follows.
            logger.debug("Could not send the update of %s: the connection is closed.", name)
