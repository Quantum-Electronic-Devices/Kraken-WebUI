"""Tests of the repository of the configuration database."""

from datetime import UTC, datetime
from unittest import mock
from uuid import UUID, uuid4

import pymongo.errors
from bson import Binary
from django.test import SimpleTestCase, override_settings

from configdb import repository as repository_module
from configdb.repository import (
    DatabaseUnavailable,
    DocumentNotFound,
    DuplicateKey,
    UnknownCollection,
    ValidationFailed,
    from_bson,
    get_repository,
    reset_repository,
    to_bson,
)
from configdb.schema import COLLECTIONS, CollectionSpec, SensorHostModel
from service.tests.helpers import isolate_settings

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
        with self.assertRaises(DuplicateKey):
            self.repository.update("hosts", other["id"], {"port": 1234}, partial=True)
        # A document does not collide with itself
        self.repository.update("hosts", host["id"], {"label": "Renamed"}, partial=True)

        self.repository.create("generic-sensors", generic_data(host["id"]))
        with self.assertRaises(DuplicateKey):
            self.repository.create("generic-sensors", generic_data(host["id"]))
        self.repository.create("tinkerforge-sensors", tinkerforge_data())
        with self.assertRaises(DuplicateKey):
            self.repository.create("tinkerforge-sensors", tinkerforge_data())
        self.repository.create("labnode-sensors", labnode_data())
        with self.assertRaises(DuplicateKey):
            self.repository.create("labnode-sensors", labnode_data())

    def test_duplicate_key_error_of_the_database(self):
        """A violated unique index of the database, e.g. due to a race, is reported as well."""
        self.raw_collection("tinkerforge-sensors").create_index("uid", unique=True)
        self.repository.create("tinkerforge-sensors", tinkerforge_data())
        with mock.patch.object(self.repository, "_check_unique"), self.assertRaises(DuplicateKey):
            self.repository.create("tinkerforge-sensors", tinkerforge_data())

    def test_collection_without_unique_index(self):
        """Collections without a unique index accept identical documents."""
        spec = CollectionSpec("copies", "Copies", SensorHostModel, "Copies", "No unique index")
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
            uuidRepresentation="standard",
            tz_aware=True,
            serverSelectionTimeoutMS=2500,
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
