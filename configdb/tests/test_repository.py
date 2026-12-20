"""Tests of the repository of the configuration database."""

from datetime import UTC, datetime
from unittest import mock
from uuid import UUID, uuid4

import bson.tz_util
import pymongo.errors
from bson import Binary
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from kraken_config_models import CollectionMetadata

from configdb import changes
from configdb import repository as repository_module
from configdb import status as config_status
from configdb.repository import (
    REVISION_LENGTH,
    ConfigRepository,
    DatabaseRefused,
    DatabaseUnavailable,
    DocumentNotFound,
    DuplicateKey,
    RevisionMismatch,
    UnknownCollection,
    ValidationFailed,
    compute_revision,
    database_error,
    from_bson,
    get_repository,
    parse_revision,
    reconnect_repository,
    reset_repository,
    to_bson,
    version_filter,
)
from configdb.schema import COLLECTIONS, CollectionSpec, SensorHostModel
from service.tests.helpers import SERVER_RESPONSE_PARTS, isolate_settings, refused_by_server

from .fixtures import generic_data, host_data, labnode_data, make_repository, tinkerforge_data


class ConversionTests(SimpleTestCase):
    """Conversion between BSON and Python values."""

    def test_round_trip(self):
        """UUIDs are stored as binary subtype 4, nested in dicts and lists."""
        uuid = uuid4()
        stored = to_bson({"a": [uuid], "b": 1})
        self.assertEqual(stored, {"a": [Binary.from_uuid(uuid)], "b": 1})
        self.assertEqual(from_bson(stored), {"a": [uuid], "b": 1})

    def test_datetimes_are_truncated_to_milliseconds(self):
        """BSON stores datetimes with millisecond precision."""
        self.assertEqual(to_bson(datetime(2026, 1, 1, microsecond=123456)), datetime(2026, 1, 1, microsecond=123000))

    def test_datetimes(self):
        """Naive datetimes, as returned by MongoDB, are UTC. Aware datetimes are kept."""
        naive = datetime(2026, 1, 2, 3, 4, 5)
        self.assertEqual(from_bson(naive), naive.replace(tzinfo=UTC))
        aware = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        self.assertIs(from_bson(aware), aware)

    def test_other_binaries(self):
        """Binaries that are not standard UUIDs are kept."""
        legacy = Binary(b"\x00" * 16, 3)
        self.assertIs(from_bson(legacy), legacy)


class RepositoryTests(SimpleTestCase):
    """Reading and writing documents."""

    def setUp(self):
        self.repository = make_repository()

    def raw_collection(self, slug):
        """Return the MongoDB collection of a slug."""
        return self.repository.database[COLLECTIONS[slug].collection]

    def test_create_and_read(self):
        """Created documents are validated, get an id and timestamps, and are returned JSON-safe."""
        host = self.repository.create("hosts", host_data(id="ignored", date_created="ignored"))
        UUID(host["id"])
        self.assertEqual(host["hostname"], "192.0.2.1")
        self.assertEqual(host["node_id"], "00000000-0000-0000-0000-000000000000")
        self.assertEqual(host["date_created"], host["date_modified"])
        self.assertTrue(host["date_created"].endswith("Z"))
        self.assertEqual(self.repository.get("hosts", host["id"]), host)
        self.assertEqual(self.repository.get("hosts", UUID(host["id"])), host)
        self.assertEqual(self.repository.list("hosts"), [host])

        raw = self.raw_collection("hosts").find_one()
        self.assertEqual(raw["_id"], Binary.from_uuid(UUID(host["id"])))
        self.assertNotIn("id", raw)

        generic = self.repository.create("generic-sensors", generic_data(host["id"]))
        self.assertEqual(generic["host"], host["id"])
        self.assertEqual(generic["on_read"]["kwargs"], {"length": 100})
        self.assertEqual(self.raw_collection("generic-sensors").find_one()["host"], Binary.from_uuid(UUID(host["id"])))
        self.assertEqual(self.repository.create("tinkerforge-sensors", tinkerforge_data())["uid"], 12345)
        self.assertEqual(self.repository.create("labnode-sensors", labnode_data())["config"]["16"]["interval"], 1000)

    def test_a_labnode_config_is_created_with_the_uuid_of_the_labnode(self):
        """The daemon finds the config of a LabNode by its id, so the id is kept. Other collections ignore it."""
        uuid = uuid4()
        labnode = self.repository.create("labnode-sensors", labnode_data(id=str(uuid)))
        self.assertEqual(labnode["id"], str(uuid))
        self.assertNotEqual(
            self.repository.create("tinkerforge-sensors", tinkerforge_data(id=str(uuid)))["id"], str(uuid)
        )
        # Without an id, one is created
        UUID(self.repository.create("labnode-sensors", labnode_data(uid=2))["id"])
        # A second config of the same LabNode is refused
        with self.assertRaises(DuplicateKey) as context:
            self.repository.create("labnode-sensors", labnode_data(id=str(uuid), uid=3))
        self.assertEqual(context.exception.fields, ("id",))
        with self.assertRaises(ValidationFailed):
            self.repository.create("labnode-sensors", labnode_data(id="not-a-uuid", uid=4))

    def test_read_documents_written_by_the_daemon(self):
        """Documents written with naive datetimes (as returned by pymongo without tz_aware) are read as UTC."""
        model = SensorHostModel(**host_data())
        document = model.model_dump()
        document["_id"] = Binary.from_uuid(document.pop("id"))
        document["date_created"] = document["date_modified"] = datetime(2026, 1, 1)
        document["node_id"] = Binary.from_uuid(document["node_id"])
        self.raw_collection("hosts").insert_one(document)
        host = self.repository.get("hosts", model.id)
        self.assertEqual(host["date_created"], "2026-01-01T00:00:00Z")
        self.assertNotIn("_invalid", host)

    def test_invalid_documents_are_listed(self):
        """Documents that do not validate are returned with their errors."""
        self.repository.create("hosts", host_data())
        legacy_id = Binary(b"\x01" * 16, 3)
        self.raw_collection("hosts").insert_one({"_id": legacy_id, "hostname": "broken", "port": 0})
        valid, invalid = self.repository.list("hosts")
        self.assertNotIn("_invalid", valid)
        self.assertEqual(invalid["hostname"], "broken")
        self.assertEqual(invalid["id"], "AQEBAQEBAQEBAQEBAQEBAQ==")
        self.assertIn(["port"], [error["loc"] for error in invalid["_invalid"]])

    def test_validation_errors(self):
        """Invalid documents are rejected with JSON-safe errors, including those of custom validators."""
        with self.assertRaises(ValidationFailed) as context:
            self.repository.create("hosts", host_data(sad=1, port=70000))
        errors = {error["loc"][0]: error for error in context.exception.errors}
        # Only the fields to correct: pydantic also reports the dates, which a default factory fills in from the others
        self.assertEqual(sorted(errors), ["port", "sad"])
        self.assertEqual(errors["port"]["type"], "less_than_equal")
        self.assertIn("Invalid secondary address", errors["sad"]["msg"])
        self.assertIsInstance(errors["sad"]["ctx"]["error"], str)
        self.assertEqual(self.repository.list("hosts"), [])

    def test_unknown_collection(self):
        """Unknown slugs are rejected."""
        for method, args in (("list", ()), ("get", (uuid4(),)), ("create", ({},)), ("delete", (uuid4(),))):
            with self.subTest(method=method), self.assertRaises(UnknownCollection):
                getattr(self.repository, method)("nope", *args)

    def test_not_found(self):
        """Unknown ids and ids that are not UUIDs are not found."""
        for doc_id in (uuid4(), "not-a-uuid"):
            with self.subTest(doc_id=doc_id):
                with self.assertRaises(DocumentNotFound):
                    self.repository.get("hosts", doc_id)
                with self.assertRaises(DocumentNotFound):
                    self.repository.update("hosts", doc_id, host_data())
                with self.assertRaises(DocumentNotFound):
                    self.repository.delete("hosts", doc_id)

    def test_update(self):
        """Updates keep the id and creation date, and set the modification date."""
        host = self.repository.create("hosts", host_data())
        old = datetime(2020, 1, 1)
        self.raw_collection("hosts").update_one({}, {"$set": {"date_created": old, "date_modified": old}})
        host = self.repository.get("hosts", host["id"])
        updated = self.repository.update("hosts", host["id"], host_data(port=4321, id=str(uuid4())))
        self.assertEqual(updated["id"], host["id"])
        self.assertEqual(updated["port"], 4321)
        self.assertEqual(updated["date_created"], host["date_created"])
        self.assertGreater(updated["date_modified"], host["date_modified"])
        self.assertEqual(self.repository.list("hosts"), [updated])

        # A full update replaces the document, so missing fields take their default
        updated = self.repository.update("hosts", host["id"], host_data(description="Lab 1"))
        self.assertEqual(updated["description"], "Lab 1")
        self.assertEqual(updated["port"], 1234)

    def test_partial_update(self):
        """Partial updates change only the given fields."""
        host = self.repository.create("hosts", host_data(description="Lab 1"))
        updated = self.repository.update("hosts", host["id"], {"enabled": False}, partial=True)
        self.assertFalse(updated["enabled"])
        self.assertEqual(updated["description"], "Lab 1")
        with self.assertRaises(ValidationFailed):
            self.repository.update("hosts", host["id"], {"port": -1}, partial=True)
        self.assertEqual(self.repository.get("hosts", host["id"]), updated)

    def test_repair_invalid_document(self):
        """An invalid document without timestamps can be fixed by an update."""
        doc_id = uuid4()
        self.raw_collection("hosts").insert_one({"_id": Binary.from_uuid(doc_id), "hostname": "broken"})
        self.assertIn("_invalid", self.repository.get("hosts", doc_id))
        repaired = self.repository.update("hosts", doc_id, host_data(), partial=True)
        self.assertEqual(repaired["hostname"], "192.0.2.1")
        self.assertNotIn("_invalid", self.repository.get("hosts", doc_id))

    def test_delete(self):
        """Deleted documents are gone."""
        host = self.repository.create("hosts", host_data())
        self.repository.delete("hosts", host["id"])
        self.assertEqual(self.repository.list("hosts"), [])
        with self.assertRaises(DocumentNotFound):
            self.repository.delete("hosts", host["id"])

    def test_duplicate_keys(self):
        """The unique indexes of the daemon are enforced, even without the index in the database."""
        host = self.repository.create("hosts", host_data())
        other = self.repository.create("hosts", host_data(port=1))
        with self.assertRaises(DuplicateKey) as context:
            self.repository.create("hosts", host_data())
        self.assertEqual(context.exception.fields, ("hostname", "port"))
        self.assertEqual(context.exception.among, "enabled hosts")
        self.assertEqual(str(context.exception), "Another of the enabled hosts has the same hostname, port.")
        with self.assertRaises(DuplicateKey):
            self.repository.update("hosts", other["id"], {"port": 1234}, partial=True)
        # A document does not collide with itself
        self.repository.update("hosts", host["id"], {"label": "Renamed"}, partial=True)
        # The models strip the spaces around a hostname (kraken-config-models 5.4.3): a padded hostname collides with
        # the same host; an empty one is refused
        with self.assertRaises(DuplicateKey):
            self.repository.create("hosts", host_data(hostname="\t192.0.2.1 \n"))
        self.assertEqual(self.repository.create("hosts", host_data(hostname=" 192.0.2.9 "))["hostname"], "192.0.2.9")
        with self.assertRaises(ValidationFailed):
            self.repository.create("hosts", host_data(hostname="   "))

        self.repository.create("generic-sensors", generic_data(host["id"]))
        with self.assertRaises(DuplicateKey):
            self.repository.create("generic-sensors", generic_data(host["id"]))
        self.repository.create("tinkerforge-sensors", tinkerforge_data())
        with self.assertRaises(DuplicateKey):
            self.repository.create("tinkerforge-sensors", tinkerforge_data())
        self.repository.create("labnode-sensors", labnode_data())
        with self.assertRaises(DuplicateKey):
            self.repository.create("labnode-sensors", labnode_data())

    def test_unique_among_enabled_hosts(self):
        """Only enabled hosts must have a unique hostname and port: an old, disabled host may keep them."""
        old = self.repository.create("hosts", host_data(enabled=False))
        new = self.repository.create("hosts", host_data())
        # A disabled host is not checked and may share the hostname and port of an enabled one
        self.repository.create("hosts", host_data(enabled=False))
        self.repository.update("hosts", old["id"], {"label": "Old"}, partial=True)
        # Enabling a disabled duplicate fails
        with self.assertRaises(DuplicateKey) as context:
            self.repository.update("hosts", old["id"], {"enabled": True}, partial=True)
        self.assertEqual(context.exception.fields, ("hostname", "port"))
        # Once the new host is disabled, the old one can be enabled again
        self.repository.update("hosts", new["id"], {"enabled": False}, partial=True)
        self.repository.update("hosts", old["id"], {"enabled": True}, partial=True)
        self.assertEqual(len(self.repository.list("hosts")), 3)

    def test_duplicate_key_error_of_the_database(self):
        """A violated unique index of the database, e.g. due to a race, is reported as well."""
        self.raw_collection("tinkerforge-sensors").create_index("uid", unique=True)
        self.repository.create("tinkerforge-sensors", tinkerforge_data())
        with mock.patch.object(self.repository, "_check_unique"), self.assertRaises(DuplicateKey):
            self.repository.create("tinkerforge-sensors", tinkerforge_data())

    def test_collection_without_unique_index(self):
        """Collections without a unique index accept identical documents."""
        metadata = CollectionMetadata(name="Copies", model=SensorHostModel)
        spec = CollectionSpec("copies", metadata, SensorHostModel, "Copies", "copy", "No unique index")
        with mock.patch.dict(COLLECTIONS, {"copies": spec}):
            self.repository.create("copies", host_data())
            self.repository.create("copies", host_data())
            self.assertEqual(len(self.repository.list("copies")), 2)

    def test_deleted_while_updating(self):
        """A document deleted between reading and replacing it is not found."""
        host = self.repository.create("hosts", host_data())
        collection = self.raw_collection("hosts")
        original_replace = collection.replace_one

        def delete_then_replace(*args, **kwargs):
            collection.delete_many({})
            return original_replace(*args, **kwargs)

        with mock.patch.object(type(collection), "replace_one", side_effect=delete_then_replace, autospec=False):
            with self.assertRaises(DocumentNotFound):
                self.repository.update("hosts", host["id"], host_data())

    def test_database_unavailable(self):
        """Errors of the database are wrapped."""
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        self.repository.database = mock.MagicMock()
        collection = self.repository.database.__getitem__.return_value
        for name in ("find", "find_one", "insert_one", "replace_one", "delete_one"):
            getattr(collection, name).side_effect = error
        doc_id = uuid4()
        calls = (
            lambda: self.repository.list("hosts"),
            lambda: self.repository.get("hosts", doc_id),
            lambda: self.repository.create("hosts", host_data()),
            lambda: self.repository.delete("hosts", doc_id),
        )
        for call in calls:
            with self.assertRaisesRegex(DatabaseUnavailable, "No servers found"):
                call()

    def test_database_refused(self):
        """Errors the server answers with are reported with their reason, e.g. a user without write privileges."""
        message = 'not authorized on sensor_config to execute command { insert: "Host" }'
        error = pymongo.errors.OperationFailure(
            message, 13, {"ok": 0.0, "errmsg": message, "code": 13, "codeName": "Unauthorized"}
        )
        self.repository.database = mock.MagicMock()
        self.repository.database.__getitem__.return_value.find_one.return_value = None
        self.repository.database.__getitem__.return_value.insert_one.side_effect = error
        with self.assertRaises(DatabaseRefused) as context:
            self.repository.create("hosts", host_data())
        self.assertEqual(
            str(context.exception),
            "The configuration database refused the request (Unauthorized): not authorized on sensor_config to "
            "execute command insert. The database user needs the role readWrite on the database sensor_config.",
        )


class StorableTests(SimpleTestCase):
    """Documents that are valid, but that the database cannot store."""

    def setUp(self):
        self.repository = make_repository()

    def test_values_the_database_cannot_store(self):
        """
        A value that BSON cannot hold, e.g. an integer of more than 8 bytes or a key with a NUL character, is a
        validation error. The arguments of a function call take any value, so the models let these through.
        """
        created = self.repository.create("tinkerforge-sensors", tinkerforge_data())
        huge_arg = [{"function": "set_period", "args": [2**70], "timeout": 1}]
        huge_kwarg = [{"function": "set_period", "kwargs": {"period": 2**70}, "timeout": 1}]
        null_key = [{"function": "set_period", "kwargs": {"period": {"a\x00b": 1}}, "timeout": 1}]
        for data in ({"on_connect": huge_arg}, {"on_connect": huge_kwarg}, {"on_connect": null_key}):
            with self.subTest(data=data):
                with self.assertRaises(ValidationFailed) as context:
                    self.repository.create("tinkerforge-sensors", tinkerforge_data(uid=7) | data)
                self.assertEqual(context.exception.errors[0]["loc"], [])
                self.assertIn("The database cannot store the document: ", context.exception.errors[0]["msg"])
                with self.assertRaises(ValidationFailed):
                    self.repository.update("tinkerforge-sensors", created["id"], data, partial=True)
        (stored,) = self.repository.list("tinkerforge-sensors")
        self.assertEqual((stored["uid"], stored["_revision"]), (created["uid"], created["_revision"]))


class DatabaseErrorTests(SimpleTestCase):
    """The classification of the errors of pymongo."""

    def test_unreachable(self):
        """Errors without an answer of the server: the database is unavailable."""
        for error in (pymongo.errors.ServerSelectionTimeoutError("No servers"), pymongo.errors.AutoReconnect("reset")):
            self.assertIsInstance(database_error(error, "db"), DatabaseUnavailable)
        # The answer of the server that pymongo appends is left out
        error = pymongo.errors.AutoReconnect("connection reset, full error: {'ok': 0.0,\n 'errmsg': 'x'}")
        self.assertEqual(str(database_error(error, "db")), "connection reset")

    def test_not_primary(self):
        """A write to a secondary member of a replica set: a message for the administrator, without the raw answer."""
        details = {"ok": 0.0, "errmsg": "not primary", "code": 10107, "codeName": "NotWritablePrimary"}
        error = pymongo.errors.NotPrimaryError(f"not primary, full error: {details}", details)
        refused = database_error(error, "db")
        self.assertIsInstance(refused, DatabaseRefused)
        self.assertTrue(
            str(refused).startswith("The configuration database cannot save changes: the web interface is ")
        )
        self.assertIn("remove directConnection=true from the host on the settings page", str(refused))
        self.assertNotIn("full error", str(refused))

    def test_refused(self):
        """Answers with an error: the reason, with hints for privileges and authentication."""
        failed = pymongo.errors.OperationFailure(
            "Authentication failed.",
            18,
            {"errmsg": "Authentication failed.", "code": 18, "codeName": "AuthenticationFailed"},
        )
        self.assertEqual(
            str(database_error(failed, "db")),
            "The configuration database refused the request (AuthenticationFailed): Authentication failed. Check the "
            "username and password of the configuration database on the settings page.",
        )
        rule = pymongo.errors.WriteError(
            "Document failed validation", 121, {"errmsg": "Document failed validation", "code": 121}
        )
        self.assertEqual(
            str(database_error(rule, "db")),
            "The configuration database refused the request (error 121): Document failed validation.",
        )
        bare = pymongo.errors.OperationFailure("Something", 2)
        self.assertEqual(
            str(database_error(bare, "db")), "The configuration database refused the request (error 2): Something."
        )

    def test_refused_without_server_response(self):
        """Only the message of the server, never its whole response with the signed cluster time."""
        error = refused_by_server('not authorized on db to execute command { insert: "Host", ordered: true }')
        message = str(database_error(error, "db"))
        self.assertEqual(
            message,
            "The configuration database refused the request (Unauthorized): not authorized on db to execute command "
            "insert. The database user needs the role readWrite on the database db.",
        )
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, message)


class RevisionTests(SimpleTestCase):
    """The revision of a stored document."""

    def setUp(self):
        self.repository = make_repository(uuidRepresentation="standard", tz_aware=True)
        self.addCleanup(changes.reset_change_hub)

    def raw_collection(self, slug):
        """Return the MongoDB collection of a slug."""
        return self.repository.database[COLLECTIONS[slug].collection]

    def test_same_content_same_revision(self):
        """The revision does not depend on the representation of UUIDs and UTC datetimes or on the key order."""
        uuid, node = uuid4(), uuid4()
        naive = datetime(2026, 1, 2, 3, 4, 5, 123000)
        variants = [
            {"_id": uuid, "node_id": node, "date": naive, "nested": {"a": 1, "b": [node]}},
            {"_id": Binary.from_uuid(uuid), "node_id": Binary.from_uuid(node), "date": naive.replace(tzinfo=UTC),
             "nested": {"b": [Binary.from_uuid(node)], "a": 1}},
            {"nested": {"a": 1, "b": [node]}, "date": naive.replace(tzinfo=bson.tz_util.utc), "node_id": node,
             "_id": Binary.from_uuid(uuid)},
        ]  # fmt: skip
        revisions = {compute_revision(variant) for variant in variants}
        self.assertEqual(len(revisions), 1)
        revision = revisions.pop()
        self.assertRegex(revision, f"^[0-9a-f]{{{REVISION_LENGTH}}}$")
        # Any change gives a new revision
        changed = [
            variants[0] | {"extra": None},
            variants[0] | {"date": naive.replace(microsecond=124000)},
            variants[0] | {"nested": {"a": 1.0, "b": [node]}},
            {key: value for key, value in variants[0].items() if key != "node_id"},
        ]
        self.assertNotIn(revision, {compute_revision(variant) for variant in changed})
        # Values without a JSON representation are converted to strings or base64
        self.assertEqual(len(compute_revision({"_id": Binary(b"\x01" * 16, 3), "x": bson.ObjectId()})), 16)

    def test_written_revision_is_read_back(self):
        """The revision returned by a write is the one of the stored document, on every code path."""
        host = self.repository.create("hosts", host_data(id="x", _revision="ignored"))
        raw = self.raw_collection("hosts").find_one()
        self.assertEqual(host["_revision"], compute_revision(raw))
        self.assertNotIn("_revision", raw)
        self.assertEqual(self.repository.get("hosts", host["id"])["_revision"], host["_revision"])
        self.assertEqual(self.repository.list("hosts")[0]["_revision"], host["_revision"])
        self.assertEqual(ConfigRepository.read_document("hosts", raw), host)
        # The same document as returned by pymongo with uuidRepresentation="standard" (UUID objects)
        self.assertEqual(ConfigRepository.read_document("hosts", from_bson(raw)), host)
        updated = self.repository.update("hosts", host["id"], {"port": 2}, partial=True)
        self.assertNotEqual(updated["_revision"], host["_revision"])
        self.assertEqual(self.repository.get("hosts", host["id"])["_revision"], updated["_revision"])

    def test_change_outside_the_web_interface(self):
        """A change by mongosh changes the revision, even without touching date_modified; invalid documents too."""
        host = self.repository.create("hosts", host_data())
        self.raw_collection("hosts").update_one({}, {"$set": {"port": 0}})
        invalid = self.repository.get("hosts", host["id"])
        self.assertIn("_invalid", invalid)
        self.assertNotEqual(invalid["_revision"], host["_revision"])
        self.assertEqual(invalid["date_modified"], host["date_modified"])

    def test_parse_revision(self):
        """The If-Match value may be quoted."""
        self.assertEqual(parse_revision(' "abc" '), "abc")
        self.assertEqual(parse_revision("abc"), "abc")
        self.assertEqual(parse_revision(' W/"abc" '), "abc")  # A weak entity tag, e.g. from a proxy
        self.assertEqual(parse_revision('"'), '"')

    def test_version_filter(self):
        """The filter matches exactly the stored version, even with values that look like expressions."""
        collection = self.raw_collection("hosts")
        collection.insert_one({"_id": 1, "a": "$a", "b": {"c": [1, 2]}})
        raw = collection.find_one()
        self.assertEqual(collection.count_documents(version_filter(raw)), 1)
        collection.update_one({"_id": 1}, {"$set": {"z": 1}})
        self.assertEqual(collection.count_documents(version_filter(raw)), 0)
        collection.update_one({"_id": 1}, {"$unset": {"z": 1}, "$set": {"b.c": [1, 2, 3]}})
        self.assertEqual(collection.count_documents(version_filter(raw)), 0)


class ConditionalWriteTests(TestCase):
    """Updates and deletions conditional on the revision, and the writers."""

    def setUp(self):
        # The writers are remembered by the ids of the users
        self.users = {name: str(get_user_model().objects.create_user(name).pk) for name in ("alice", "bob", "carol")}
        self.repository = make_repository()
        self.host = self.repository.create("hosts", host_data(), user=self.users["alice"])
        self.collection = self.repository.database[COLLECTIONS["hosts"].collection]
        self.addCleanup(changes.reset_change_hub)

    def change_before(self, method):
        """Let another writer change the document right before the given method of the collection runs."""
        original = getattr(self.collection, method)

        def change_then_call(*args, **kwargs):
            self.collection.update_one({}, {"$set": {"label": "theirs"}})
            return original(*args, **kwargs)

        return mock.patch.object(type(self.collection), method, side_effect=change_then_call, autospec=False)

    def test_writers_are_remembered(self):
        """The user of every write is remembered with the revision written; without a user nothing is."""
        self.assertEqual(changes.lookup_writer("hosts", self.host["id"], self.host["_revision"]), self.users["alice"])
        updated = self.repository.update("hosts", self.host["id"], {"port": 2}, True, revision=self.host["_revision"])
        self.assertIsNone(changes.lookup_writer("hosts", self.host["id"], updated["_revision"]))
        self.repository.delete("hosts", self.host["id"], user=self.users["bob"])
        self.assertEqual(changes.lookup_writer("hosts", self.host["id"], None), self.users["bob"])

    def test_update_with_matching_revision(self):
        """The revision may be quoted like an entity tag."""
        updated = self.repository.update(
            "hosts",
            self.host["id"],
            {"label": "mine"},
            partial=True,
            revision=f'"{self.host["_revision"]}"',
            user=self.users["bob"],
        )
        self.assertEqual(updated["label"], "mine")
        self.assertEqual(changes.lookup_writer("hosts", self.host["id"], updated["_revision"]), self.users["bob"])

    def test_update_with_stale_revision(self):
        """A stale revision fails before validation, with the current document and its writer."""
        current = self.repository.update(
            "hosts", self.host["id"], {"label": "new"}, partial=True, user=self.users["carol"]
        )
        with self.assertRaises(RevisionMismatch) as context:
            self.repository.update("hosts", self.host["id"], {"port": "invalid"}, revision=self.host["_revision"])
        self.assertEqual(context.exception.document, current)
        self.assertEqual(context.exception.changed_by, "carol")
        self.assertEqual(self.repository.get("hosts", self.host["id"]), current)

    def test_stale_revision_names_the_writer_as_now(self):
        """The writer of the current revision is named by the current username: renamed since, or deleted since."""
        self.repository.update("hosts", self.host["id"], {"label": "new"}, partial=True, user=self.users["carol"])
        carol = get_user_model().objects.get(pk=self.users["carol"])
        carol.username = "caroline"
        carol.save()
        with self.assertRaises(RevisionMismatch) as context:
            self.repository.update("hosts", self.host["id"], {}, partial=True, revision=self.host["_revision"])
        self.assertEqual(context.exception.changed_by, "caroline")
        carol.delete()
        with self.assertRaises(RevisionMismatch) as context:
            self.repository.delete("hosts", self.host["id"], revision=self.host["_revision"])
        self.assertEqual(context.exception.changed_by, changes.DELETED_WRITER)

    def test_update_race(self):
        """A change between the check and the write is detected atomically: nothing is written."""
        with self.change_before("replace_one"), self.assertRaises(RevisionMismatch) as context:
            self.repository.update("hosts", self.host["id"], {"label": "mine"}, True, revision=self.host["_revision"])
        self.assertEqual(context.exception.document["label"], "theirs")
        self.assertIsNone(context.exception.changed_by)
        self.assertEqual(self.repository.get("hosts", self.host["id"])["label"], "theirs")

    def test_update_without_revision_overwrites(self):
        """Without a revision, a change in between is overwritten (the former behaviour)."""
        with self.change_before("replace_one"):
            updated = self.repository.update("hosts", self.host["id"], {"label": "mine"}, partial=True)
        self.assertEqual(self.repository.get("hosts", self.host["id"]), updated)

    def test_deleted_during_conditional_update(self):
        """A document deleted between the check and the write is not found."""
        original = self.collection.replace_one

        def delete_then_replace(*args, **kwargs):
            self.collection.delete_many({})
            return original(*args, **kwargs)

        with mock.patch.object(type(self.collection), "replace_one", side_effect=delete_then_replace, autospec=False):
            with self.assertRaises(DocumentNotFound):
                self.repository.update("hosts", self.host["id"], {}, partial=True, revision=self.host["_revision"])

    def test_delete_with_revision(self):
        """A stale revision or a change in between prevent the deletion; a matching revision deletes."""
        with self.assertRaises(RevisionMismatch):
            self.repository.delete("hosts", self.host["id"], revision="0" * REVISION_LENGTH)
        with self.change_before("delete_one"), self.assertRaises(RevisionMismatch) as context:
            self.repository.delete("hosts", self.host["id"], revision=self.host["_revision"])
        current = context.exception.document
        self.assertEqual(current["label"], "theirs")
        self.repository.delete("hosts", self.host["id"], revision=current["_revision"])
        with self.assertRaises(DocumentNotFound):
            self.repository.delete("hosts", self.host["id"], revision=current["_revision"])
        with self.assertRaises(DocumentNotFound):
            self.repository.delete("hosts", self.host["id"])

    def test_failed_delete_keeps_earlier_writer(self):
        """A failed deletion sets the writer back to the user of an earlier deletion instead of removing it."""
        doc_id = self.host["id"]
        changes.remember_writer(
            "hosts", doc_id, None, self.users["carol"]
        )  # An earlier deletion of a document with this id
        with self.change_before("delete_one"), self.assertRaises(RevisionMismatch):
            self.repository.delete("hosts", doc_id, revision=self.host["_revision"], user=self.users["bob"])
        self.assertEqual(changes.lookup_writer("hosts", doc_id, None), self.users["carol"])

    def test_failed_delete_forgets_writer(self):
        """
        A failed deletion leaves no writer behind, so that a later deletion by someone else is not attributed to the
        user; a successful one is attributed.
        """
        doc_id = self.host["id"]
        with self.change_before("delete_one"), self.assertRaises(RevisionMismatch):
            self.repository.delete("hosts", doc_id, revision=self.host["_revision"], user=self.users["bob"])
        self.assertIsNone(changes.lookup_writer("hosts", doc_id, None))
        with mock.patch.object(type(self.collection), "delete_one", side_effect=pymongo.errors.PyMongoError("down")):
            with self.assertRaises(DatabaseUnavailable):
                self.repository.delete("hosts", doc_id, user=self.users["bob"])
        self.assertIsNone(changes.lookup_writer("hosts", doc_id, None))
        self.collection.delete_many({})  # Deleted outside the web interface
        self.assertIsNone(changes.lookup_writer("hosts", doc_id, None))
        other = self.repository.create("hosts", host_data(port=2))
        self.repository.delete("hosts", other["id"], revision=other["_revision"], user=self.users["carol"])
        self.assertEqual(changes.lookup_writer("hosts", other["id"], None), self.users["carol"])

    def test_writes_are_published_locally(self):
        """Every write is handed to the change hub, which publishes it only without change streams."""
        with mock.patch.object(repository_module, "publish_local_change") as publish:
            created = self.repository.create("hosts", host_data(port=2))
            updated = self.repository.update("hosts", created["id"], {"port": 3}, partial=True)
            self.repository.delete("hosts", created["id"])
        self.assertEqual(
            publish.call_args_list,
            [
                mock.call("insert", "hosts", created["id"], created),
                mock.call("update", "hosts", created["id"], updated),
                mock.call("delete", "hosts", created["id"], None),
            ],
        )


class GetRepositoryTests(SimpleTestCase):
    """The shared repository configured in the settings."""

    databases = {"default"}  # The effective settings read the settings page

    def setUp(self):
        isolate_settings(self)
        reset_repository()
        self.addCleanup(reset_repository)

    @override_settings(
        KRAKEN_CONFIG_DATABASE={
            "host": "mongodb://db:27017",
            "username": "kraken",
            "password": "secret",
            "database": "sensors",
            "timeout": 2.5,
        }
    )
    def test_with_credentials(self):
        """The client is configured like the one of the daemon and shared."""
        with mock.patch.object(repository_module.pymongo, "MongoClient") as client_class:
            repository = get_repository()
            self.assertIs(get_repository(), repository)
        client_class.assert_called_once_with(
            "mongodb://db:27017",
            event_listeners=[mock.ANY],
            uuidRepresentation="standard",
            tz_aware=True,
            serverSelectionTimeoutMS=2500,
            username="kraken",
            password="secret",
        )
        client_class.return_value.__getitem__.assert_called_once_with("sensors")
        reset_repository()
        client_class.return_value.close.assert_called_once_with()
        reset_repository()  # Resetting twice does nothing
        client_class.return_value.close.assert_called_once_with()

    @override_settings(
        KRAKEN_CONFIG_DATABASE={
            "host": "mongodb://kraken:s%40cret@db:27017",
            "username": "ignored",
            "password": "ignored",
            "database": "sensors",
            "timeout": 2.5,
        }
    )
    def test_credentials_in_host(self):
        """Credentials in the host replace the separate username and password."""
        with mock.patch.object(repository_module.pymongo, "MongoClient") as client_class:
            get_repository()
        client_class.assert_called_once_with(
            "mongodb://kraken:s%40cret@db:27017",
            event_listeners=[mock.ANY],
            uuidRepresentation="standard",
            tz_aware=True,
            serverSelectionTimeoutMS=2500,
        )

    @override_settings(
        KRAKEN_CONFIG_DATABASE={"host": "nope://db", "username": None, "password": None, "database": "x", "timeout": 1}
    )
    def test_invalid_host(self):
        """A client that cannot be created is reported as the status of the database, and tried again."""
        with self.assertRaisesMessage(DatabaseUnavailable, "Invalid URI scheme"):
            get_repository()
        self.assertEqual(config_status.get_status()["state"], config_status.DISCONNECTED)
        self.assertIn("Invalid URI scheme", config_status.get_status()["reason"])
        reconnect_repository()  # The error is reported, not raised
        self.assertEqual(config_status.get_status()["state"], config_status.DISCONNECTED)

    def test_host_refused_by_the_driver(self):
        """The driver refuses some hosts with other errors than its own, e.g. a port: reported in the same way."""
        for host, reason in (
            ("mongodb://db.example.com:99999", "Port must be an integer between 0 and 65535"),
            ("mongodb://u:s%40cret@db.example.com:port", "Port contains non-digit characters"),
            ("mongodb://db.example.com/?tls=true&tlsCAFile=/nonexistent/ca.pem", "The tlscafile file is not readable"),
        ):
            config = {"host": host, "username": None, "password": None, "database": "x", "timeout": 1}
            with self.subTest(host=host), override_settings(KRAKEN_CONFIG_DATABASE=config):
                reset_repository()
                with self.assertRaisesMessage(DatabaseUnavailable, reason):
                    get_repository()
                self.assertEqual(config_status.get_status()["state"], config_status.DISCONNECTED)
                self.assertIn(reason, config_status.get_status()["reason"])
                reconnect_repository()  # The error is reported, not raised
                self.assertEqual(config_status.get_status()["state"], config_status.DISCONNECTED)

    def test_reconnect(self):
        """The client is replaced by one with the current settings, which reports the status from now on."""
        with mock.patch.object(repository_module.pymongo, "MongoClient") as client_class:
            first = get_repository()
            reconnect_repository()
            self.assertIsNot(get_repository(), first)
        first.client.close.assert_called_once_with()
        first_monitor = client_class.call_args_list[0].kwargs["event_listeners"][0]
        second_monitor = client_class.call_args_list[1].kwargs["event_listeners"][0]
        self.assertIsInstance(second_monitor, config_status.TopologyMonitor)
        self.assertIsNot(first_monitor, second_monitor)
        self.assertEqual(config_status.get_status()["state"], config_status.CONNECTING)
        # The monitor checks the privileges of the user with the client
        with mock.patch.object(repository_module, "write_problem", return_value="No") as write_problem:
            self.assertEqual(second_monitor.check(), "No")
        write_problem.assert_called_once_with(client_class.return_value, mock.ANY)

    def test_write_problem(self):
        """The privileges of the user tell whether it may change the database."""
        client = mock.MagicMock()
        command = client.__getitem__.return_value.command

        def privileges(*actions):
            resource = {"db": "cfg", "collection": ""}
            privilege = {"resource": resource, "actions": list(actions)}
            return {"authInfo": {"authenticatedUsers": [{"user": "u"}], "authenticatedUserPrivileges": [privilege]}}

        command.return_value = privileges("find", "insert", "update", "remove")
        self.assertIsNone(repository_module.write_problem(client, "cfg"))
        client.__getitem__.assert_called_with("cfg")
        command.assert_called_with({"connectionStatus": 1, "showPrivileges": True})
        command.return_value = privileges("find")
        self.assertEqual(
            repository_module.write_problem(client, "cfg"),
            "The user may not change the database cfg (missing: insert, update, remove). Grant it readWrite.",
        )

    @override_settings(
        KRAKEN_CONFIG_DATABASE={
            "host": "mongodb://localhost:27017",
            "username": None,
            "password": None,
            "database": "sensor_config",
            "timeout": 0.1,
        }
    )
    def test_without_credentials(self):
        """Without credentials, none are passed to the client. Connecting is deferred until the first query."""
        repository = get_repository()
        self.assertEqual(repository.database.name, "sensor_config")
        self.assertEqual(repository.client.options.server_selection_timeout, 0.1)
        self.assertIsNone(repository.client.options.pool_options._credentials)  # pylint: disable=protected-access
