"""Tests of the rows of the channels in the sensor data database, with a fake PostgreSQL server."""

from unittest import mock
from uuid import UUID, uuid4

import mongomock
import psycopg
import pymongo.errors
from bson import Binary
from django.test import SimpleTestCase, TestCase, override_settings
from pydantic import ValidationError

from configdb.datadb import (
    ChannelState,
    DataDatabase,
    channel_keys,
    insert_states,
    requested_states,
)
from configdb.repository import ConfigRepository, DatabaseUnavailable, DuplicateKey
from configdb.schema import DatabaseConfigModel, GenericSensorModel, SensorHostModel, TinkerforgeSensorModel
from service.tests.fake_postgres import FakeServer
from service.tests.helpers import DEFAULT_DATA_DATABASE, isolate_settings

from .fixtures import generic_data, host_data, tinkerforge_data

DATA_DATABASE = DEFAULT_DATA_DATABASE | {"host": "pg:5433", "username": "kraken", "password": "secret"}

AVAILABLE = {"available": True, "configured": True, "reason": None}
DISABLED = {"enabled": False, "label": ""}


def channel(database=None, **changes):
    """A channel of a Tinkerforge sensor, with a database section if given."""
    data = {"interval": 1, "topic": "sensors/t", "unit": "K"} | changes
    if database is not None:
        data["database"] = database
    return data


def store(label):
    """A database section that stores the data."""
    return {"enabled": True, "label": label}


class ChannelTests(SimpleTestCase):
    """The channels of a document and their sections."""

    def test_channel_keys(self):
        """Generic sensors are sid 0. Channels that are no objects and sids that are not integers are left out."""
        self.assertEqual(channel_keys(GenericSensorModel, {}), {0: None})
        self.assertEqual(channel_keys(SensorHostModel, {}), {})
        self.assertEqual(channel_keys(TinkerforgeSensorModel, {"config": None}), {})
        document = {"config": {"0": channel(), "2": "invalid", "x": channel(), "3": channel()}}
        self.assertEqual(channel_keys(TinkerforgeSensorModel, document), {0: "0", 3: "3"})

    def test_requested_states(self):
        """Channels without a section in the data are None."""
        model = TinkerforgeSensorModel.model_validate(
            tinkerforge_data(config={"0": channel(store(" T ")), "1": channel(), "2": channel({"label": ""})})
        )
        self.assertEqual(requested_states(model), {0: ChannelState(True, "T"), 1: None, 2: ChannelState()})
        host = str(uuid4())
        generic = GenericSensorModel.model_validate(generic_data(host))
        self.assertEqual(requested_states(generic), {0: None})
        generic = GenericSensorModel.model_validate(generic_data(host, database={"label": "DMM"}))
        self.assertEqual(requested_states(generic), {0: ChannelState(False, "DMM")})

    def test_insert_states(self):
        """Every channel gets a section, the default without a row."""
        document = {"config": {"0": channel(), "1": channel()}}
        insert_states(TinkerforgeSensorModel, document, {1: ChannelState(True, "H"), 7: ChannelState(True, "X")})
        self.assertEqual(document["config"]["0"]["database"], DISABLED)
        self.assertEqual(document["config"]["1"]["database"], store("H"))
        document = {}
        insert_states(GenericSensorModel, document, {})
        self.assertEqual(document, {"database": DISABLED})


class LabelTests(SimpleTestCase):
    """The label of a section."""

    def test_label(self):
        """A section needs the key label; storing the data needs a label that is not blank."""
        for section, loc in (({"enabled": False}, "label"), ({"enabled": True, "label": "  "}, "label")):
            with self.subTest(section=section):
                with self.assertRaises(ValidationError) as context:
                    DatabaseConfigModel.model_validate(section)
                self.assertEqual(context.exception.errors()[0]["loc"], (loc,))
        self.assertEqual(DatabaseConfigModel.model_validate({"label": " "}).label, "")


@override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE)
class RowTests(TestCase):  # pylint: disable=too-many-public-methods
    """Every channel of a sensor has a row; the sections are read from and written to the rows."""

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

    def stored(self):
        """The stored Tinkerforge sensor."""
        return self.client["sensor_config"]["TinkerforgeSensor"].find_one()

    def test_lifecycle(self):
        """Rows are inserted, relabelled, disabled and enabled again, never deleted. The uuid is the document id."""
        sensor = self.create({"0": channel(store("Temperature")), "1": channel()})
        self.assertEqual(self.server.table(), [(1, "Temperature", True, 0), (2, "", False, 1)])
        self.assertEqual(self.server.rows[0].uuid, UUID(sensor["id"]))
        self.assertEqual(sensor["config"]["0"]["database"], store("Temperature"))
        self.assertEqual(sensor["config"]["1"]["database"], DISABLED)
        self.assertEqual(sensor["_data_db"], AVAILABLE)
        # The sections are not stored in the configuration database
        self.assertNotIn("database", self.stored()["config"]["0"])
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
        writes = [statement for statement in self.server.statements if not statement.startswith("SELECT")]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("UPDATE sensors SET enabled = false WHERE uuid = %s AND enabled AND NOT"))

        # A removed channel is disabled.
        sensor = self.update(sensor, {"0": channel(store("Lab temperature"))})
        self.assertEqual(self.server.table(), [(1, "Lab temperature", True, 0), (2, "H", False, 1)])

        self.assertEqual(self.repository.get("tinkerforge-sensors", sensor["id"]), sensor)
        self.repository.delete("tinkerforge-sensors", sensor["id"], revision=sensor["_revision"])
        self.assertEqual(self.server.table(), [(1, "Lab temperature", False, 0), (2, "H", False, 1)])

    def test_rows_are_added_silently(self):
        """A channel without a row gets one, disabled; a channel without a section keeps its row as it is."""
        self.client["sensor_config"]["TinkerforgeSensor"].insert_one(
            {"_id": Binary.from_uuid(UUID(int=1)), "label": "Old", "uid": 1, "config": {"0": channel(), "1": channel()}}
        )
        self.server.add("Made elsewhere", True, 0, UUID(int=1))
        sensor = self.repository.get("tinkerforge-sensors", str(UUID(int=1)))
        self.assertEqual(sensor["config"]["0"]["database"], store("Made elsewhere"))
        self.assertEqual(sensor["config"]["1"]["database"], DISABLED)
        self.assertEqual(self.server.table(), [(1, "Made elsewhere", True, 0)])  # Reading writes nothing
        self.repository.update("tinkerforge-sensors", sensor["id"], {"label": "Old"}, partial=True)
        self.assertEqual(self.server.table(), [(1, "Made elsewhere", True, 0), (2, "", False, 1)])

    def test_enabled_row_is_preferred(self):
        """The enabled row is read and updated, even if a newer disabled one exists."""
        sensor = self.create({"0": channel()})
        uuid = UUID(sensor["id"])
        self.server.rows[0].label = "Oldest"
        self.server.add("Old", True, 0, uuid)
        self.server.add("Newer", False, 0, uuid)
        self.assertEqual(
            self.repository.get("tinkerforge-sensors", sensor["id"])["config"]["0"]["database"], store("Old")
        )
        self.update(sensor, {"0": channel(store("Current"))})
        self.assertEqual(
            self.server.table(), [(1, "Oldest", False, 0), (2, "Current", True, 0), (3, "Newer", False, 0)]
        )

    def test_disabling_disables_every_row_of_the_channel(self):
        """Duplicate enabled rows of a channel are all disabled."""
        sensor = self.create({"0": channel(store("A"))})
        self.server.add("B", True, 0, UUID(sensor["id"]))
        self.update(sensor, {"0": channel({"enabled": False, "label": "B"})})
        self.assertEqual(self.server.table(), [(1, "A", False, 0), (2, "B", False, 0)])

    def test_hosts_have_no_rows(self):
        """Hosts have no channels: the sensor data database is not connected."""
        host = self.repository.create("hosts", host_data())
        self.assertNotIn("_data_db", host)
        self.assertNotIn("_data_db", self.repository.get("hosts", host["id"]))
        self.repository.delete("hosts", host["id"])
        self.assertEqual(self.server.connections, [])

    def test_generic_sensor(self):
        """A generic sensor is a single channel, sid 0."""
        host = self.repository.create("hosts", host_data())
        sensor = self.repository.create("generic-sensors", generic_data(host["id"], database=store("DMM")))
        self.assertEqual(self.server.table(), [(1, "DMM", True, 0)])
        self.assertEqual(sensor["database"], store("DMM"))
        self.assertNotIn("database", self.client["sensor_config"]["GenericSensor"].find_one())
        self.repository.delete("generic-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "DMM", False, 0)])

    def assert_unavailable(self, reason, configured=True, readable=False):
        """
        A sensor is saved without its rows and, unless ``readable``, read without its sections; ``reason`` says why.
        """
        sensor = self.create({"0": channel(store("T"))})
        self.assertEqual(self.client["sensor_config"]["TinkerforgeSensor"].count_documents({}), 1)
        self.assertEqual(self.server.rows, [])
        self.assertNotIn("database", sensor["config"]["0"])
        self.assertEqual(sensor["_data_db"]["available"], False)
        self.assertEqual(sensor["_data_db"]["configured"], configured)
        self.assertRegex(sensor["_data_db"]["reason"], reason)
        read = self.repository.get("tinkerforge-sensors", sensor["id"])
        self.assertEqual(read["_data_db"], AVAILABLE if readable else sensor["_data_db"])
        with self.assertLogs("configdb.repository", "WARNING"):
            self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.client["sensor_config"]["TinkerforgeSensor"].count_documents({}), 0)

    def test_not_configured(self):
        """Without a host, the sensor data database is not configured."""
        with override_settings(KRAKEN_DATA_DATABASE=DEFAULT_DATA_DATABASE):
            self.assert_unavailable("No host of the sensor data database is configured", configured=False)

    def test_invalid_host(self):
        """An invalid host is reported."""
        with override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE | {"host": "pg:99999"}):
            self.assert_unavailable("ValueError: Must be a hostname")

    def test_url_password_hidden(self):
        """A password of the URL echoed by an error is hidden."""
        host = "postgres://kraken:s%40cret@pg/x"
        factory = mock.Mock(side_effect=psycopg.OperationalError(f"no {host}"))
        self.repository = ConfigRepository(self.client, "sensor_config", DataDatabase(factory))
        with override_settings(KRAKEN_DATA_DATABASE=DATA_DATABASE | {"host": host}):
            self.assert_unavailable(r"^no postgres://kraken:\*{8}@pg/x$")
        self.assertEqual(factory.call_args.kwargs["password"], "s@cret")

    def test_connection_failure(self):
        """An unreachable server is reported."""
        self.server.down = True
        self.assert_unavailable("^connection refused$")

    def test_statement_failure(self):
        """A failing statement is reported, e.g. a missing privilege. The rows are rolled back."""
        self.server.fail_on = "UPDATE"
        self.assert_unavailable("InsufficientPrivilege: permission denied", readable=True)

    def test_commit_failure(self):
        """A failed commit is reported. Saving the sensor again writes the rows."""
        self.server.fail_commit = True
        sensor = self.create({"0": channel(store("T"))})
        self.assertRegex(sensor["_data_db"]["reason"], "commit failed")
        self.assertEqual(self.server.rows, [])
        self.server.fail_commit = False
        self.update(sensor, {"0": channel(store("T"))})
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_failed_write_changes_no_rows(self):
        """If the configuration cannot be written, the rows are not changed."""
        self.create({"0": channel(store("T"))})
        with self.assertRaises(DuplicateKey):
            self.create({"0": channel(store("Other"))})
        sensor = self.repository.list("tinkerforge-sensors")[0]
        collection = type(self.client["sensor_config"]["TinkerforgeSensor"])
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        with mock.patch.object(collection, "delete_one", side_effect=error):
            with self.assertRaises(DatabaseUnavailable):
                self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_list_without_sections(self):
        """The list and the stream do not read the rows."""
        self.create({"0": channel(store("T"))})
        connections = len(self.server.connections)
        sensor = self.repository.list("tinkerforge-sensors")[0]
        self.assertNotIn("database", sensor["config"]["0"])
        self.assertNotIn("_data_db", sensor)
        self.assertEqual(len(self.server.connections), connections)

    def test_server_fields_ignored(self):
        """``_data_db`` in the data is ignored."""
        sensor = self.create({"0": channel()})
        sensor = self.update(sensor | {"_data_db": {"available": False}}, sensor["config"])
        self.assertEqual(sensor["_data_db"], AVAILABLE)

    def test_unknown_uuid(self):
        """Rows of other sensors are not changed."""
        self.server.add("Other", True, 0, uuid4())
        self.create({"0": channel(store("T"))})
        self.assertEqual(self.server.table(), [(1, "Other", True, 0), (2, "T", True, 0)])
