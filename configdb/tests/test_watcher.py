"""Tests of the change stream watcher of the configuration database."""

import asyncio
from datetime import UTC, datetime
from unittest import mock
from uuid import uuid4

import pymongo.errors
from bson import Binary, Timestamp
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings

from configdb import watcher as watcher_module
from configdb.changes import (
    ChangeHub,
    get_change_hub,
    publish_local_change,
    remember_writer,
    reset_change_hub,
    reset_event,
)
from configdb.changes import status_event as make_status
from configdb.repository import ConfigRepository, to_bson
from configdb.schema import LabnodeSensor, SensorHostModel, TinkerforgeSensor
from configdb.watcher import (
    NOT_A_REPLICA_SET_REASON,
    UNREACHABLE_REASON,
    ChangeStreamWatcher,
    MongoChangeSource,
    change_time,
    ensure_watcher_started,
    is_not_a_replica_set,
    restart_watcher,
    stop_watcher,
)
from service.tests.helpers import SERVER_RESPONSE_PARTS, isolate_settings, refused_by_server

from .fixtures import host_data, labnode_data, tinkerforge_data

NOT_A_REPLICA_SET = pymongo.errors.OperationFailure(
    "The $changeStream stage is only supported on replica sets", code=40573
)
WALL_TIME = datetime(2026, 12, 4, 10, 32, 7, 123000, tzinfo=UTC)
# The real asyncio.sleep, as the tests replace it.
real_sleep = asyncio.sleep


class FakeStream:
    """
    A change stream returning the given items. An item is a (change, resume token) tuple or an exception to raise.

    After the last item, the stream waits forever, unless ``end`` is True.
    """

    def __init__(self, *items, resume_token=None, end=False):
        self.items = list(items)
        self.resume_token = resume_token
        self.end = end
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.items:
            if self.end:
                raise StopAsyncIteration
            await asyncio.Event().wait()
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        event, self.resume_token = item
        return event

    async def close(self):
        """Close the stream."""
        self.closed = True


class FakeSource:
    """Returns the given streams or raises the given exceptions in turn. Then it waits forever."""

    def __init__(self, *results):
        self.results = list(results)
        self.tokens = []
        self.closed = False

    async def open(self, resume_token):
        """Open the next stream."""
        self.tokens.append(resume_token)
        if not self.results:
            await asyncio.Event().wait()
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def close(self):
        """Close the client."""
        self.closed = True


def stored_host(**changes):
    """A host as stored in the database."""
    document = SensorHostModel(**host_data(**changes)).model_dump()
    document["_id"] = document.pop("id")
    return to_bson(document)


def stored_sensor(model, data):
    """A sensor as stored in the shared collection."""
    document = model(**data).model_dump()
    document["_id"] = document.pop("id")
    return to_bson(document)


def change(operation, raw=None, doc_id=None, coll="SensorHost", **extra):
    """A change stream event."""
    event = {"operationType": operation, "ns": {"db": "sensor_config", "coll": coll}}
    if raw is not None or doc_id is not None:
        event["documentKey"] = {"_id": raw["_id"] if raw is not None else doc_id}
    if operation in ("insert", "update", "replace"):
        event["fullDocument"] = raw
    return event | extra


class WatcherTestCase(SimpleTestCase):
    """A fresh hub with a subscription and short reconnect intervals."""

    def setUp(self):
        reset_change_hub()
        self.addCleanup(reset_change_hub)
        self.hub = get_change_hub()
        self.subscription = self.hub.subscribe()
        self.sleeps: list[float] = []

        async def sleep(delay, *args, **kwargs):
            self.sleeps.append(delay)
            await real_sleep(0)

        patcher = mock.patch.object(watcher_module.asyncio, "sleep", side_effect=sleep)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_watcher(self, source, until):
        """Run a watcher until the condition is met, then stop it."""
        watcher = ChangeStreamWatcher(self.hub, source)
        watcher.start()
        self.assertIs(watcher.start(), watcher._task)  # pylint: disable=protected-access
        try:
            for _ in range(1000):
                if until(watcher):
                    break
                await real_sleep(0.001)
            else:  # pragma: no cover
                self.fail("Timeout")
        finally:
            await watcher.stop()
        self.assertFalse(watcher.running)
        self.assertTrue(source.closed)
        return watcher

    def events(self):
        """Return the published events as (name, data) tuples."""
        return [(event.name, event.data) for event in self.subscription.drain()]


class EventTests(WatcherTestCase, TestCase):
    """The change stream events are converted to change events."""

    @staticmethod
    async def renamed_and_deleted_writers():
        """The ids of two users: alice, renamed to alicia since, and bob, deleted since."""
        alice = await get_user_model().objects.acreate_user("alice")
        bob = await get_user_model().objects.acreate_user("bob")
        writers = str(alice.pk), str(bob.pk)
        alice.username = "alicia"
        await alice.asave()
        await bob.adelete()
        return writers

    async def test_changes(self):
        """
        Inserts, updates, replacements and deletions; other collections and operations are ignored. The events name the
        writers by their current username, a writer deleted since as such.
        """
        writers = await self.renamed_and_deleted_writers()
        host = stored_host()
        updated = stored_host(id=host["_id"].as_uuid(), port=2)
        other = stored_host()
        doc_id = str(host["_id"].as_uuid())
        expected_update = ConfigRepository.read_document("hosts", updated)
        remember_writer("hosts", doc_id, expected_update["_revision"], writers[0])
        remember_writer("hosts", doc_id, None, writers[1])
        stream = FakeStream(
            (change("insert", host, wallTime=WALL_TIME), {"t": 1}),
            (change("insert", other, coll="Other"), {"t": 2}),
            (change("update", updated, clusterTime=Timestamp(1764844327, 1)), {"t": 3}),
            (change("replace", updated), {"t": 4}),
            (change("update", None, doc_id=host["_id"]), {"t": 5}),  # Deleted before the lookup
            (change("createIndexes"), {"t": 6}),
            (change("delete", doc_id=host["_id"].as_uuid()), {"t": 7}),
            resume_token={"t": 0},
        )
        # The watcher has handled the last change once it took its resume token (the label is looked up in between)
        watcher = await self.run_watcher(FakeSource(stream), lambda watcher: watcher.resume_token == {"t": 7})
        self.assertTrue(stream.closed)
        self.assertEqual(watcher.resume_token, {"t": 7})
        events = self.events()
        self.assertEqual(events[0], ("status", {"live": True}))
        changes = [data for name, data in events[1:]]
        self.assertEqual([data["op"] for data in changes], ["insert", "update", "update", "delete"])
        insert, update, replace, delete = changes
        self.assertEqual(
            insert,
            {
                "op": "insert",
                "slug": "hosts",
                "id": doc_id,
                "document": ConfigRepository.read_document("hosts", host),
                "revision": ConfigRepository.read_document("hosts", host)["_revision"],
                "user": None,
                "time": "2026-12-04T10:32:07.123Z",
            },
        )
        self.assertEqual(update["document"], expected_update)
        self.assertEqual(update["user"], "alicia")
        self.assertEqual(update["time"], "2025-12-04T10:32:07.000Z")
        self.assertEqual(replace["document"], expected_update)
        self.assertEqual((delete["id"], delete["document"], delete["revision"]), (doc_id, None, None))
        self.assertEqual(delete["user"], "a deleted user")
        self.assertEqual((self.hub.last_change or {}).get("writer"), writers[1])

    async def test_sensors_of_the_shared_collection(self):
        """
        A sensor of the shared collection is published under the slug of its type. Its deletion does not tell the
        type, so it is published for the slug of every type, by the user who deleted it through the web interface.
        """
        alice = await get_user_model().objects.acreate_user("alice")
        sensors = [stored_sensor(TinkerforgeSensor, tinkerforge_data()), stored_sensor(LabnodeSensor, labnode_data())]
        unknown = sensors[0] | {"_id": Binary.from_uuid(uuid4()), "type": "other"}
        doc_id = str(sensors[1]["_id"].as_uuid())
        remember_writer("labnode-sensors", doc_id, None, str(alice.pk))
        stream = FakeStream(
            (change("insert", sensors[0], coll="Sensor"), {"t": 1}),
            (change("update", sensors[1], coll="Sensor"), {"t": 2}),
            (change("insert", unknown, coll="Sensor"), {"t": 3}),
            (change("delete", doc_id=sensors[1]["_id"], coll="Sensor"), {"t": 4}),
            resume_token={"t": 0},
        )
        await self.run_watcher(FakeSource(stream), lambda watcher: watcher.resume_token == {"t": 4})
        changes = [data for name, data in self.events()[1:]]
        self.assertEqual(
            [(data["op"], data["slug"]) for data in changes[:2]],
            [("insert", "tinkerforge-sensors"), ("update", "labnode-sensors")],
        )
        self.assertEqual(changes[1]["document"], ConfigRepository.read_document("labnode-sensors", sensors[1]))
        deletions = changes[2:]
        self.assertEqual(
            sorted(data["slug"] for data in deletions), ["generic-sensors", "labnode-sensors", "tinkerforge-sensors"]
        )
        for data in deletions:
            self.assertEqual((data["op"], data["id"], data["user"]), ("delete", doc_id, "alice"))

    async def test_deletion_of_a_document_created_again(self):
        """
        A document that was deleted through the web interface, created again with its id (e.g. restored from a backup)
        and then deleted outside the web interface was not deleted by the user of the first deletion.
        """
        alice = await get_user_model().objects.acreate_user("alice")
        host = stored_host()
        doc_id = str(host["_id"].as_uuid())
        remember_writer("hosts", doc_id, None, str(alice.pk))
        stream = FakeStream(
            (change("delete", doc_id=host["_id"]), {"t": 1}),
            (change("insert", host), {"t": 2}),
            (change("delete", doc_id=host["_id"]), {"t": 3}),
            resume_token={"t": 0},
        )
        await self.run_watcher(FakeSource(stream), lambda watcher: watcher.resume_token == {"t": 3})
        changes = [data for name, data in self.events()[1:]]
        self.assertEqual(
            [(data["op"], data["user"]) for data in changes], [("delete", "alice"), ("insert", None), ("delete", None)]
        )

    async def test_dropped_collections(self):
        """Dropping or renaming a collection of the configuration or the database resets the clients."""
        stream = FakeStream(
            (change("drop"), 1),
            (change("drop", coll="Other"), 2),
            (change("rename", coll="Other", to={"db": "sensor_config", "coll": "SensorHost"}), 3),
            (change("rename", coll="Other", to={"db": "sensor_config", "coll": "Other2"}), 4),
            ({"operationType": "dropDatabase", "ns": {"db": "sensor_config"}}, 5),
            ({"operationType": "invalidate"}, 6),
        )
        await self.run_watcher(FakeSource(stream), lambda _: stream.resume_token == 6)
        self.assertEqual(self.events(), [("status", {"live": True})] + [("reset", {})] * 3)

    def test_change_time(self):
        """The wall time is preferred, then the cluster time."""
        self.assertEqual(change_time({"wallTime": WALL_TIME, "clusterTime": Timestamp(0, 1)}), WALL_TIME)
        self.assertEqual(change_time({"clusterTime": Timestamp(0, 1)}), datetime(1970, 1, 1, tzinfo=UTC))
        self.assertIsNone(change_time({}))


class ReconnectTests(WatcherTestCase):
    """Errors, resuming and back-off."""

    async def test_resume_after_error(self):
        """A lost stream is resumed after the last event; no reset is needed."""
        host = stored_host()
        first = FakeStream((change("insert", host), {"t": 1}), pymongo.errors.AutoReconnect("connection lost"))
        second = FakeStream(resume_token={"t": 2})
        source = FakeSource(first, second)

        def resumed(_):
            return len(source.tokens) == 2 and self.hub.status is not None and self.hub.status.data["live"]

        watcher = await self.run_watcher(source, resumed)
        self.assertEqual(source.tokens, [None, {"t": 1}])
        self.assertTrue(first.closed)
        self.assertEqual(watcher.resume_token, {"t": 2})
        events = self.events()
        self.assertEqual([name for name, _ in events], ["status", "change", "status", "status"])
        self.assertEqual(
            events[2][1],
            {"live": False, "reason": UNREACHABLE_REASON},
        )
        self.assertEqual(events[3][1], {"live": True})
        self.assertEqual(self.sleeps, [watcher_module.RECONNECT_INTERVAL_MIN])

    async def test_backoff(self):
        """The interval doubles up to the maximum while the database is unreachable; a reset follows the outage."""
        unreachable = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        source = FakeSource(*[unreachable] * 7, FakeStream())
        await self.run_watcher(source, lambda _: self.hub.status == make_status(True))
        self.assertEqual(self.sleeps, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0])
        self.assertEqual(
            self.events(),
            [
                ("status", {"live": False, "reason": UNREACHABLE_REASON}),
                ("status", {"live": True}),
                ("reset", {}),
            ],
        )

    async def test_resume_token_lost(self):
        """If the stream cannot be resumed, a new one is started at once and the clients are reset."""
        first = FakeStream(({"operationType": "createIndexes"}, {"t": 1}), pymongo.errors.AutoReconnect("lost"))
        history_lost = pymongo.errors.OperationFailure("Resume point no longer in the oplog", code=286)
        source = FakeSource(first, history_lost, FakeStream(resume_token={"t": 9}))
        watcher = await self.run_watcher(source, lambda w: w.resume_token == {"t": 9})
        self.assertEqual(source.tokens, [None, {"t": 1}, None])
        self.assertEqual(self.sleeps, [1.0])
        self.assertEqual([name for name, _ in self.events()], ["status", "status", "status", "reset"])
        self.assertEqual(watcher.resume_token, {"t": 9})

    async def test_stream_errors(self):
        """Other errors of the server and unexpected errors are reported and retried; so is a closed stream."""
        unauthorized = pymongo.errors.OperationFailure("not authorized", code=13)
        invalid_uri = pymongo.errors.InvalidURI("Invalid URI mongodb://u:s%40cret@db")
        source = FakeSource(unauthorized, ValueError("boom"), invalid_uri, FakeStream(end=True), FakeStream())
        with self.assertLogs(watcher_module.logger, "ERROR") as logs:
            await self.run_watcher(source, lambda _: len(source.tokens) == 5)
        self.assertIn("Unexpected error", "\n".join(logs.output))
        reasons = [data.get("reason") for name, data in self.events() if name == "status"]
        self.assertEqual(
            reasons,
            [
                "The change stream failed (error code 13).",
                "Unexpected error (ValueError).",
                "The configuration database returned an error (InvalidURI).",
                None,
                "The change stream was closed.",
                None,
            ],
        )
        self.assertEqual(self.sleeps, [1.0, 2.0, 4.0, 1.0])
        self.assertIn("(not authorized", logs.output[0])
        self.assertIn("mongodb://u:********@db", "\n".join(logs.output))
        self.assertNotIn("s%40cret", "\n".join(logs.output))

    async def test_server_response_not_logged(self):
        """Only the message of the server is logged, never its whole response with the signed cluster time."""
        first = FakeStream(({"operationType": "createIndexes"}, {"t": 1}), pymongo.errors.AutoReconnect("lost"))
        history_lost = refused_by_server("Resume point no longer in the oplog", 286, "ChangeStreamHistoryLost")
        unauthorized = refused_by_server("not authorized on sensor_config to execute command { aggregate: 1 }")
        source = FakeSource(first, history_lost, unauthorized, FakeStream())
        with self.assertLogs(watcher_module.logger, "WARNING") as logs:
            await self.run_watcher(source, lambda _: len(source.tokens) == 4)
        output = "\n".join(logs.output)
        self.assertIn("Cannot resume the change stream (Resume point no longer in the oplog). Starting", output)
        self.assertIn(
            "The change stream failed (error code 13). Retrying. (not authorized on sensor_config to execute command "
            "{ aggregate: 1 })",
            output,
        )
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, output)


class StandaloneTests(WatcherTestCase):
    """MongoDB without change streams."""

    def test_detection(self):
        """The error is recognised by its code or by its message."""
        self.assertTrue(is_not_a_replica_set(NOT_A_REPLICA_SET))
        self.assertTrue(
            is_not_a_replica_set(pymongo.errors.OperationFailure("$changeStream is only supported on replica sets"))
        )
        self.assertFalse(is_not_a_replica_set(pymongo.errors.OperationFailure("other", code=1)))
        self.assertFalse(is_not_a_replica_set(ValueError("only supported on replica sets")))

    async def test_local_publishing(self):
        """The writes of this process are published while change streams are not supported, and only then."""
        source = FakeSource(NOT_A_REPLICA_SET, NOT_A_REPLICA_SET)
        with self.assertLogs(watcher_module.logger, "WARNING") as logs:
            watcher = ChangeStreamWatcher(self.hub, source)
            watcher.start()
            while len(source.tokens) < 3:
                await real_sleep(0.001)
        self.assertEqual(len(logs.output), 1)  # Logged once
        self.assertEqual(self.sleeps, [watcher_module.UNSUPPORTED_RETRY_INTERVAL] * 2)
        self.assertEqual(self.events(), [("status", {"live": False, "reason": NOT_A_REPLICA_SET_REASON})])
        self.assertTrue(self.hub.publishes_local_changes)
        self.assertTrue(publish_local_change("delete", "hosts", "a", None))
        await real_sleep(0)
        self.assertEqual([data["op"] for _, data in self.events()], ["delete"])
        await watcher.stop()
        self.assertFalse(self.hub.publishes_local_changes)

    async def test_becomes_replica_set(self):
        """Once change streams work, the writes of this process are no longer published twice; clients reset."""
        source = FakeSource(NOT_A_REPLICA_SET, FakeStream())
        with self.assertLogs(watcher_module.logger, "WARNING"):
            await self.run_watcher(source, lambda _: self.hub.status == make_status(True))
        self.assertFalse(self.hub.publishes_local_changes)
        self.assertEqual(
            self.events(),
            [
                ("status", {"live": False, "reason": NOT_A_REPLICA_SET_REASON}),
                ("status", {"live": True}),
                ("reset", {}),
            ],
        )


class MongoChangeSourceTests(SimpleTestCase):
    """Opening change streams with the async client."""

    async def test_open_and_close(self):
        """The client is created once with the options; the stream watches the configuration collections."""
        client_factory = mock.MagicMock()
        client = client_factory.return_value
        client.close = mock.AsyncMock()
        watch = client.__getitem__.return_value.watch = mock.AsyncMock()
        source = MongoChangeSource("mongodb://db", "sensors", {"tz_aware": True}, client_factory=client_factory)
        self.assertIs(await source.open(None), watch.return_value)
        await source.open({"_data": "token"})
        client_factory.assert_called_once_with("mongodb://db", tz_aware=True)
        client.__getitem__.assert_called_with("sensors")
        pipeline = MongoChangeSource.pipeline(["Sensor", "SensorHost"])
        self.assertEqual(
            watch.await_args_list,
            [
                mock.call(pipeline, full_document="updateLookup", resume_after=None),
                mock.call(pipeline, full_document="updateLookup", resume_after={"_data": "token"}),
            ],
        )
        self.assertEqual(pipeline[0]["$match"]["$or"][1], {"operationType": {"$in": ["dropDatabase", "invalidate"]}})
        await source.close()
        client.close.assert_awaited_once_with()
        await source.close()  # Closing twice is a no-op
        client.close.assert_awaited_once_with()


class WatcherLifecycleTests(SimpleTestCase):
    """One watcher per process, started lazily and restarted with new settings."""

    databases = {"default"}  # The effective settings read the settings page

    def setUp(self):
        isolate_settings(self)
        reset_change_hub()
        self.addCleanup(reset_change_hub)
        self.sources: list[FakeSource] = []

        def factory(hub):
            source = FakeSource()
            self.sources.append(source)
            return ChangeStreamWatcher(hub, source)

        patcher = mock.patch.object(watcher_module, "watcher_factory", side_effect=factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_ensure_started(self):
        """The watcher is started once per event loop."""
        watcher = ensure_watcher_started()
        self.assertTrue(watcher.running)
        self.assertIs(ensure_watcher_started(), watcher)
        self.assertIs(watcher.hub, get_change_hub())
        await stop_watcher()
        self.assertFalse(watcher.running)
        self.assertTrue(self.sources[0].closed)
        await stop_watcher()  # Stopping twice is a no-op
        self.assertIsNot(ensure_watcher_started(), watcher)
        await stop_watcher()

    async def test_restart(self):
        """A running watcher is replaced and the clients reset; a watcher that never ran is not started."""
        self.assertIsNone(await restart_watcher())
        self.assertEqual(self.sources, [])
        watcher = ensure_watcher_started()
        with get_change_hub().subscribe() as subscription:
            replacement = await restart_watcher()
            self.assertIsNot(replacement, watcher)
            assert replacement is not None
            self.assertTrue(replacement.running)
            self.assertFalse(watcher.running)
            self.assertEqual(subscription.drain(), [reset_event()])
        await stop_watcher()

    @override_settings(
        KRAKEN_CONFIG_DATABASE={
            "host": "mongodb://db:27017",
            "username": "kraken",
            "password": "secret",
            "database": "sensors",
            "timeout": 2.5,
        }
    )
    def test_from_settings(self):
        """The watcher connects like the repository."""
        watcher = ChangeStreamWatcher.from_settings(ChangeHub())
        source = watcher.source
        assert isinstance(source, MongoChangeSource)
        self.assertEqual((source.host, source.database), ("mongodb://db:27017", "sensors"))
        self.assertEqual(
            source.options,
            {
                "uuidRepresentation": "standard",
                "tz_aware": True,
                "serverSelectionTimeoutMS": 2500,
                "username": "kraken",
                "password": "secret",
            },
        )

    async def test_uuid_ids(self):
        """Ids read as UUIDs (standard UUID representation) and as binaries give the same id."""
        uuid = uuid4()
        hub = ChangeHub()
        with hub.subscribe() as subscription:
            watcher = ChangeStreamWatcher(hub, FakeSource())
            await watcher.handle_change(change("delete", doc_id=uuid))
            await watcher.handle_change(change("delete", doc_id=Binary.from_uuid(uuid)))
            self.assertEqual({event.data["id"] for event in subscription.drain()}, {str(uuid)})

    async def test_stop_without_start(self):
        """Stopping a watcher that was never started only closes the connections."""
        source = FakeSource()
        watcher = ChangeStreamWatcher(ChangeHub(), source)
        await watcher.stop()
        self.assertTrue(source.closed)
        self.assertFalse(watcher.running)
