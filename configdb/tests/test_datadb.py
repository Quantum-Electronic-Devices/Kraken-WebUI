"""Tests of the sync of the sensor data database, with a fake PostgreSQL server."""

from unittest import mock
from uuid import UUID, uuid4

import mongomock
import psycopg
import pymongo.errors
from django.test import SimpleTestCase, TestCase, override_settings

from configdb.datadb import ChannelState, DataDatabase, database_sections, plan_changes
from configdb.repository import (
    ConfigRepository,
    DatabaseUnavailable,
    DataDatabaseUnavailable,
    DuplicateKey,
    ValidationFailed,
)
from service.tests.fake_postgres import FakeServer
from service.tests.helpers import DEFAULT_DATA_DATABASE, isolate_settings

from .fixtures import generic_data, host_data, tinkerforge_data

DATA_DATABASE = DEFAULT_DATA_DATABASE | {"host": "pg:5433", "username": "kraken", "password": "secret"}


def channel(database=None, **changes):
    """A channel of a Tinkerforge sensor, with a database section if given."""
    data = {"interval": 1, "topic": "sensors/t", "unit": "K"} | changes
    if database is not None:
        data["database"] = database
    return data


def store(label):
    """A database section that stores the data."""
    return {"enabled": True, "label": label}


class SectionTests(SimpleTestCase):
    """The database sections of a document and the planned changes."""

    def test_no_document(self):
        """A missing document has no sections."""
        self.assertEqual(database_sections(None), {})

    def test_generic_sensor(self):
        """A generic sensor is a single channel, sid 0."""
        self.assertEqual(database_sections({"database": store("DMM")}), {0: ChannelState(True, "DMM")})

    def test_channels(self):
        """Channels without a section, invalid channels and sids that are not integers are left out."""
        document = {
            "config": {
                "0": channel(store("Temperature")),
                "1": channel(),
                "2": "invalid",
                "x": channel(store("Invalid sid")),
                "3": channel({"label": None}),
            }
        }
        self.assertEqual(
            database_sections(document), {0: ChannelState(True, "Temperature"), 3: ChannelState(False, "")}
        )

    def test_plan(self):
        """Every channel with a section before or after is synced: removed sections are disabled."""
        before = {"config": {"0": channel(store("A")), "1": channel(store("B")), "2": channel()}}
        after = {"config": {"0": channel(store("A2")), "2": channel(), "5": channel({"enabled": False, "label": ""})}}
        self.assertEqual(
            plan_changes(before, after), {0: ChannelState(True, "A2"), 1: None, 5: ChannelState(False, "")}
        )
        self.assertEqual(plan_changes(None, {"config": {"0": channel()}}), {})


class SchemaTests(TestCase):
    """The database section of the models."""

    def setUp(self):
        self.repository = ConfigRepository(mongomock.MongoClient(), "sensor_config", DataDatabase(FakeServer().connect))

    def test_label_required(self):
        """Storing the data requires a label; it is stripped."""
        data = tinkerforge_data(config={"0": channel(store("  "))})
        with self.assertRaises(ValidationFailed) as context:
            self.repository.create("tinkerforge-sensors", data)
        self.assertEqual(context.exception.errors[0]["loc"], ["config", "0", "database", "label"])

    def test_label_stripped(self):
        """The label is stripped. A section needs a label, even if it does not store the data."""
        with override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE):
            isolate_settings(self)
            created = self.repository.create(
                "tinkerforge-sensors",
                tinkerforge_data(config={"0": channel(store(" T ")), "1": channel({"label": "H"})}),
            )
        self.assertEqual(created["config"]["0"]["database"], {"enabled": True, "label": "T"})
        self.assertEqual(created["config"]["1"]["database"], {"enabled": False, "label": "H"})
        with self.assertRaises(ValidationFailed) as context:
            self.repository.create("tinkerforge-sensors", tinkerforge_data(uid=1, config={"0": channel({})}))
        self.assertEqual(context.exception.errors[0]["loc"], ["config", "0", "database", "label"])


@override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE)
class SyncTests(TestCase):
    """Creating, changing and deleting sensors syncs the table sensors."""

    def setUp(self):
        isolate_settings(self)
        self.server = FakeServer()
        self.client = mongomock.MongoClient()
        self.repository = ConfigRepository(self.client, "sensor_config", DataDatabase(self.server.connect))

    def create(self, config):
        """Create a Tinkerforge sensor with the given channels."""
        return self.repository.create("tinkerforge-sensors", tinkerforge_data(config=config))

    def update(self, document, config):
        """Replace the channels of a sensor."""
        data = document | {"config": config}
        return self.repository.update("tinkerforge-sensors", document["id"], data, revision=document["_revision"])

    def test_lifecycle(self):
        """Rows are inserted, relabelled, disabled and enabled again, never deleted. The uuid is the document id."""
        sensor = self.create({"0": channel(store("Temperature")), "1": channel()})
        self.assertEqual(self.server.table(), [(1, "Temperature", True, 0)])
        self.assertEqual(self.server.rows[0].uuid, UUID(sensor["id"]))
        connection = self.server.connections[0]
        self.assertEqual(
            connection.options,
            {
                "host": "pg",
                "port": 5433,
                "dbname": "sensors",
                "connect_timeout": 5,
                "options": "-c statement_timeout=5000 -c lock_timeout=5000",
                "application_name": "kraken-webui",
                "user": "kraken",
                "password": "secret",
            },
        )
        self.assertTrue(connection.closed)

        sensor = self.update(
            sensor, {"0": channel({"enabled": False, "label": "Temperature"}), "1": channel(store("H"))}
        )
        self.assertEqual(self.server.table(), [(1, "Temperature", False, 0), (2, "H", True, 1)])

        # Storing again re-enables the row of the sensor, so the data continues in the same series.
        sensor = self.update(sensor, {"0": channel(store("Lab temperature")), "1": channel(store("H"))})
        self.assertEqual(self.server.table(), [(1, "Lab temperature", True, 0), (2, "H", True, 1)])

        # Unchanged rows are not written.
        self.server.statements.clear()
        sensor = self.update(sensor, {"0": channel(store("Lab temperature")), "1": channel(store("H"))})
        self.assertFalse([statement for statement in self.server.statements if not statement.startswith("SELECT")])

        # A removed channel is disabled.
        sensor = self.update(sensor, {"0": channel(store("Lab temperature"))})
        self.assertEqual(self.server.table(), [(1, "Lab temperature", True, 0), (2, "H", False, 1)])

        self.repository.delete("tinkerforge-sensors", sensor["id"], revision=sensor["_revision"])
        self.assertEqual(self.server.table(), [(1, "Lab temperature", False, 0), (2, "H", False, 1)])

    def test_enabled_row_is_preferred(self):
        """The enabled row is updated, even if a newer disabled one exists."""
        sensor = self.create({"0": channel()})
        uuid = UUID(sensor["id"])
        self.server.add("Old", True, 0, uuid)
        self.server.add("Newer", False, 0, uuid)
        self.update(sensor, {"0": channel(store("Current"))})
        self.assertEqual(self.server.table(), [(1, "Current", True, 0), (2, "Newer", False, 0)])

    def test_channels_without_section_are_not_touched(self):
        """Rows of channels without a section stay as they are; without any section nothing is connected."""
        sensor = self.create({"0": channel()})
        self.server.add("Made elsewhere", True, 0, UUID(sensor["id"]))
        self.update(sensor, {"0": channel(description="changed")})
        self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "Made elsewhere", True, 0)])
        self.assertEqual(self.server.connections, [])
        host = self.repository.create("hosts", host_data())
        self.repository.delete("hosts", host["id"])
        self.assertEqual(self.server.connections, [])

    def test_generic_sensor(self):
        """A generic sensor is synced as sid 0."""
        host = self.repository.create("hosts", host_data())
        sensor = self.repository.create("generic-sensors", generic_data(host["id"], database=store("DMM")))
        self.assertEqual(self.server.table(), [(1, "DMM", True, 0)])
        self.repository.delete("generic-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "DMM", False, 0)])

    def assert_nothing_written(self, message):
        """Saving a sensor with a section fails with ``message``, and neither database is changed."""
        with self.assertRaisesRegex(DataDatabaseUnavailable, message):
            self.create({"0": channel(store("T"))})
        self.assertEqual(self.client["sensor_config"]["TinkerforgeSensor"].count_documents({}), 0)
        self.assertEqual(self.server.rows, [])

    def test_not_configured(self):
        """Without a host, sensors with a section cannot be saved."""
        with override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE):
            self.assert_nothing_written("No host of the sensor data database is configured")

    def test_invalid_host(self):
        """An invalid host is reported."""
        with override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE | {"host": "pg:99999"}):
            self.assert_nothing_written("ValueError: Must be a hostname")

    def test_url_password_hidden(self):
        """A password of the URL echoed by an error is hidden."""
        host = "postgres://kraken:s%40cret@pg/x"
        factory = mock.Mock(side_effect=psycopg.OperationalError(f"no {host}"))
        self.repository = ConfigRepository(self.client, "sensor_config", DataDatabase(factory))
        with override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE | {"host": host}):
            self.assert_nothing_written(r"OperationalError: no postgres://kraken:\*{8}@pg/x")
        self.assertEqual(factory.call_args.kwargs["password"], "s@cret")

    def test_connection_failure(self):
        """An unreachable server is reported."""
        self.server.down = True
        self.assert_nothing_written("OperationalError: connection refused")

    def test_statement_failure(self):
        """A failing statement is reported, e.g. a missing privilege."""
        self.server.fail_on = "INSERT"
        self.assert_nothing_written("InsufficientPrivilege: permission denied")

    def test_rollback(self):
        """If the configuration cannot be written, the rows are rolled back."""
        self.create({"0": channel(store("T"))})
        with self.assertRaises(DuplicateKey):
            self.create({"0": channel(store("Other"))})
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_failed_delete_is_rolled_back(self):
        """A failed delete leaves the rows enabled."""
        sensor = self.create({"0": channel(store("T"))})
        collection = type(self.client["sensor_config"]["TinkerforgeSensor"])
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        with mock.patch.object(collection, "delete_one", side_effect=error):
            with self.assertRaises(DatabaseUnavailable):
                self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_commit_failure(self):
        """A failed commit is reported. The configuration was written then: saving it again repairs the rows."""
        self.server.fail_commit = True
        with self.assertRaisesRegex(DataDatabaseUnavailable, "commit failed"):
            self.create({"0": channel(store("T"))})
        self.assertEqual(self.server.rows, [])
        sensor = self.repository.list("tinkerforge-sensors")[0]
        self.server.fail_commit = False
        self.update(sensor, sensor["config"])
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_unknown_uuid(self):
        """Rows of other sensors are not changed."""
        self.server.add("Other", True, 0, uuid4())
        self.create({"0": channel(store("T"))})
        self.assertEqual(self.server.table(), [(1, "Other", True, 0), (2, "T", True, 0)])
