"""Tests of the change hub of the configuration database."""

import asyncio
import threading
from datetime import UTC, datetime, timedelta, timezone
from unittest import mock

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from configdb import changes
from configdb.changes import (
    DELETED_WRITER,
    ChangeHub,
    StreamEvent,
    WriterRegistry,
    change_event,
    format_time,
    get_change_hub,
    lookup_writer,
    publish_local_change,
    remember_writer,
    reset_change_hub,
    reset_event,
    restore_writer,
    status_event,
    stream_state,
    writer_label,
)


def make_change(revision="r1"):
    """A change event of a host."""
    document = {"id": "a", "label": "Host", "_revision": revision}
    return change_event("update", "hosts", "a", document, None, time=datetime(2026, 1, 1, tzinfo=UTC))


class EventTests(SimpleTestCase):
    """The events."""

    def test_status_and_reset(self):
        """The status tells whether the changes are received, and why not; a reset has no data."""
        self.assertEqual(status_event(True), StreamEvent("status", {"live": True}))
        self.assertEqual(status_event(False, "down").data, {"live": False, "reason": "down"})
        self.assertEqual(status_event(False).data, {"live": False, "reason": ""})
        self.assertEqual(reset_event(), StreamEvent("reset", {}))

    def test_change_event(self):
        """Change events carry the document, its revision, the user and the time."""
        event = make_change()
        self.assertEqual(event.name, "change")
        self.assertEqual(
            event.data,
            {
                "op": "update",
                "slug": "hosts",
                "id": "a",
                "document": {"id": "a", "label": "Host", "_revision": "r1"},
                "revision": "r1",
                "user": None,
                "time": "2026-01-01T00:00:00.000Z",
            },
        )
        deleted = change_event("delete", "hosts", "a", None, "alice")
        self.assertEqual(
            (deleted.data["document"], deleted.data["revision"], deleted.data["user"]), (None, None, "alice")
        )
        self.assertTrue(deleted.data["time"].endswith("Z"))

    def test_format_time(self):
        """Times are formatted in UTC with milliseconds, naive times are UTC."""
        self.assertEqual(format_time(datetime(2026, 12, 4, 10, 32, 7, 123456)), "2026-12-04T10:32:07.123Z")
        berlin = timezone(timedelta(hours=1))
        self.assertEqual(format_time(datetime(2026, 12, 4, 11, 32, 7, tzinfo=berlin)), "2026-12-04T10:32:07.000Z")


class HubTests(SimpleTestCase):
    """Fan-out to the subscribers."""

    async def test_publish(self):
        """Events are handed to all subscribers; unchanged status events are not published again."""
        hub = ChangeHub()
        with hub.subscribe() as first, hub.subscribe() as second:
            self.assertEqual(hub.subscriber_count, 2)
            self.assertIsNone(hub.status)
            self.assertIsNone(hub.last_change)
            hub.publish(status_event(True))
            hub.publish(status_event(True))
            hub.publish(make_change())
            self.assertEqual(hub.status, status_event(True))
            change = make_change().data
            self.assertEqual(hub.last_change, {"at": change["time"], "user": change["user"], "writer": None})
            for subscription in (first, second):
                self.assertEqual(len(subscription), 2)
                self.assertTrue(await subscription.wait(0))
                self.assertEqual([event.name for event in subscription.drain()], ["status", "change"])
                self.assertFalse(await subscription.wait(0.001))
            hub.publish(status_event(False, "down"))
            self.assertEqual(first.drain(), [status_event(False, "down")])
        self.assertEqual(hub.subscriber_count, 0)
        first.close()  # Closing twice is a no-op
        self.assertTrue(await first.wait())
        hub.unsubscribe(first)  # Unknown subscribers are ignored

    async def test_wait_is_woken_up(self):
        """A waiting subscriber is woken up by an event or by closing the hub."""
        hub = ChangeHub()
        subscription = hub.subscribe()
        asyncio.get_running_loop().call_later(0.001, hub.publish, reset_event())
        self.assertTrue(await subscription.wait(1))
        self.assertEqual(subscription.drain(), [reset_event()])
        asyncio.get_running_loop().call_later(0.001, hub.close)
        self.assertTrue(await subscription.wait(1))
        self.assertTrue(subscription.closed)
        self.assertEqual(hub.subscriber_count, 0)

    def test_overflow(self):
        """A subscriber that cannot keep up gets a reset and the current status instead of the missed events."""
        hub = ChangeHub(queue_size=2)
        with hub.subscribe() as subscription, hub.subscribe(maxsize=10) as large:
            for revision in ("r1", "r2", "r3"):
                hub.publish(make_change(revision))
            self.assertEqual(subscription.drain(), [reset_event(), make_change("r3")])
            self.assertEqual(len(large), 3)
            hub.publish(status_event(True))
            for revision in ("r4", "r5"):
                hub.publish(make_change(revision))
            self.assertEqual(subscription.drain(), [reset_event(), status_event(True), make_change("r5")])
        with self.assertRaises(ValueError):
            ChangeHub(queue_size=0)

    async def test_local_publishing(self):
        """Writes are only published if enabled, from any thread, on the loop of the hub."""
        hub = ChangeHub()
        event = make_change()
        with hub.subscribe() as subscription:
            self.assertFalse(hub.publishes_local_changes)
            self.assertFalse(hub.publish_local(event))
            hub.set_local_publishing(asyncio.get_running_loop())
            self.assertTrue(hub.publishes_local_changes)
            thread = threading.Thread(target=hub.publish_local, args=(event,))
            thread.start()
            thread.join()
            self.assertTrue(await subscription.wait(1))
            self.assertEqual(subscription.drain(), [event])
            closed_loop = asyncio.new_event_loop()
            closed_loop.close()
            hub.set_local_publishing(closed_loop)
            self.assertFalse(hub.publish_local(event))
            hub.set_local_publishing(None)
            self.assertFalse(hub.publishes_local_changes)


class WriterTests(SimpleTestCase):
    """The users who wrote the revisions."""

    def setUp(self):
        self.addCleanup(reset_change_hub)

    def test_registry(self):
        """The registry is bounded, the oldest entries are forgotten first."""
        registry = WriterRegistry(size=2)
        registry.remember("hosts", "a", "r1", "alice")
        registry.remember("hosts", "a", "r2", "bob")
        registry.remember("hosts", "a", "r1", "alice")  # Refreshed
        registry.remember("hosts", "a", None, "carol")
        self.assertEqual(registry.lookup("hosts", "a", "r1"), "alice")
        self.assertIsNone(registry.lookup("hosts", "a", "r2"))
        self.assertEqual(registry.lookup("hosts", "a", None), "carol")
        self.assertIsNone(registry.lookup("generic-sensors", "a", "r1"))
        registry.restore("hosts", "a", None, "alice", None)  # Written by another user meanwhile: kept
        self.assertEqual(registry.lookup("hosts", "a", None), "carol")
        registry.restore("hosts", "a", None, "carol", None)  # Nothing before: removed
        self.assertIsNone(registry.lookup("hosts", "a", None))

    def test_restore_keeps_earlier_writer(self):
        """A failed write sets the entry back to the earlier user instead of removing it."""
        registry = WriterRegistry()
        self.assertIsNone(registry.remember("hosts", "a", None, "alice"))
        previous = registry.remember("hosts", "a", None, "bob")
        self.assertEqual(previous, "alice")
        registry.restore("hosts", "a", None, "bob", previous)
        self.assertEqual(registry.lookup("hosts", "a", None), "alice")
        registry.clear()
        self.assertIsNone(registry.lookup("hosts", "a", "r1"))

    def test_module_functions(self):
        """Writes without a user are not remembered."""
        remember_writer("hosts", "a", "r1", "alice")
        remember_writer("hosts", "a", "r2", None)
        self.assertEqual(lookup_writer("hosts", "a", "r1"), "alice")
        self.assertIsNone(lookup_writer("hosts", "a", "r2"))
        self.assertIsNone(remember_writer("hosts", "a", "r2", None))
        restore_writer("hosts", "a", "r1", None, None)
        self.assertEqual(lookup_writer("hosts", "a", "r1"), "alice")
        previous = remember_writer("hosts", "a", "r1", "bob")
        self.assertEqual(previous, "alice")
        restore_writer("hosts", "a", "r1", "bob", previous)
        self.assertEqual(lookup_writer("hosts", "a", "r1"), "alice")


class WriterLabelTests(TestCase):
    """The writers are remembered by their id; the username is looked up when it is shown."""

    def setUp(self):
        self.alice = get_user_model().objects.create_user("alice")
        self.writer = str(self.alice.pk)

    def test_label(self):
        """The current username: a renamed user is shown with the new name, a deleted one as a deleted user."""
        self.assertIsNone(writer_label(None))
        self.assertEqual(writer_label(self.writer), "alice")
        self.alice.username = "alicia"
        self.alice.save()
        self.assertEqual(writer_label(self.writer), "alicia")
        self.alice.delete()
        self.assertEqual(writer_label(self.writer), DELETED_WRITER)

    async def test_async_label(self):
        """The same on the event loop."""
        self.assertIsNone(await changes.awriter_label(None))
        self.assertEqual(await changes.awriter_label(self.writer), "alice")
        await self.alice.adelete()
        self.assertEqual(await changes.awriter_label(self.writer), DELETED_WRITER)


class PublishLocalChangeTests(TestCase):
    """The writes of this process without change streams."""

    def setUp(self):
        reset_change_hub()
        self.addCleanup(reset_change_hub)
        self.alice = get_user_model().objects.create_user("alice")

    def test_stream_state(self):
        """The last status and change of the hub, for the pages rendered with them."""
        self.assertEqual(stream_state(), (None, None))
        hub = get_change_hub()
        self.assertEqual(stream_state(), (None, None))
        hub.publish(status_event(False, "down"))
        self.assertEqual(stream_state(), ({"live": False, "reason": "down"}, None))
        hub.publish(make_change())
        status, change = stream_state()
        self.assertEqual(status, {"live": False, "reason": "down"})
        self.assertEqual(change, {"at": "2026-01-01T00:00:00.000Z", "user": None})

    def test_stream_state_names_the_writer_as_now(self):
        """The last change names its writer by the current username: renamed since, or deleted since."""
        hub = get_change_hub()
        time = datetime(2026, 1, 1, tzinfo=UTC)
        hub.publish(change_event("update", "hosts", "a", None, "alice", writer=str(self.alice.pk), time=time))
        self.assertEqual(stream_state()[1], {"at": "2026-01-01T00:00:00.000Z", "user": "alice"})
        self.alice.username = "alicia"
        self.alice.save()
        self.assertEqual(stream_state()[1], {"at": "2026-01-01T00:00:00.000Z", "user": "alicia"})
        self.alice.delete()
        self.assertEqual(stream_state()[1], {"at": "2026-01-01T00:00:00.000Z", "user": DELETED_WRITER})

    def test_without_hub(self):
        """Without a hub nobody listens: nothing is created."""
        self.assertFalse(publish_local_change("delete", "hosts", "a", None))
        self.assertIsNone(changes._hub)  # pylint: disable=protected-access

    async def test_with_hub(self):
        """The event names the writer of the revision."""
        hub = get_change_hub()
        self.assertIs(get_change_hub(), hub)
        remember_writer("hosts", "a", "r1", str(self.alice.pk))
        document = {"id": "a", "_revision": "r1"}
        self.assertFalse(publish_local_change("update", "hosts", "a", document))  # Not enabled
        hub.set_local_publishing(asyncio.get_running_loop())
        with hub.subscribe() as subscription, mock.patch.object(changes, "datetime") as datetime_mock:
            datetime_mock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
            # Called from a thread of the web interface, not on the event loop: it reads the username
            self.assertTrue(await sync_to_async(publish_local_change)("update", "hosts", "a", document))
            await subscription.wait(1)
            (event,) = subscription.drain()
        self.assertIsInstance(event, StreamEvent)
        self.assertEqual(event.data["user"], "alice")
        self.assertEqual(event.writer, str(self.alice.pk))
        self.assertEqual(event.data["revision"], "r1")
        self.assertEqual(event.data["time"], "2026-01-01T00:00:00.000Z")

    async def test_deletion_is_named_once(self):
        """The user who deleted a document is not named for a later deletion of a document with the same id."""
        hub = get_change_hub()
        hub.set_local_publishing(asyncio.get_running_loop())
        remember_writer("hosts", "a", None, str(self.alice.pk))
        with hub.subscribe() as subscription:
            for _ in range(2):
                self.assertTrue(await sync_to_async(publish_local_change)("delete", "hosts", "a", None))
            await subscription.wait(1)
            users = [event.data["user"] for event in subscription.drain()]
        self.assertEqual(users, ["alice", None])
