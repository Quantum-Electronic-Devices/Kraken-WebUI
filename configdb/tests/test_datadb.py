"""Tests of the rows of the channels in the sensor data database, with a fake PostgreSQL server."""

from unittest import mock
from uuid import UUID, uuid4

import mongomock
import psycopg
import pymongo.errors
from bson import Binary
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from pydantic import ValidationError

from configdb.changes import reset_change_hub
from configdb.datadb import (
    ChannelState,
    DataDatabase,
    DataDatabaseNotConfigured,
    document_channels,
    insert_states,
    requested_states,
    rows_revision,
)
from configdb.repository import (
    ConfigRepository,
    DatabaseUnavailable,
    DuplicateKey,
    RevisionMismatch,
    ValidationFailed,
)
from configdb.schema import DatabaseConfigModel, GenericSensor, TinkerforgeSensor
from service.tests.fake_postgres import FakeServer

from .fixtures import generic_data, host_data, tinkerforge_data

AVAILABLE = {"available": True, "configured": True, "reason": None, "revision": mock.ANY, "changed_by": None}
DISABLED = {"enabled": False, "label": ""}


def channel(database=None, sid=0, **changes):
    """The channel `sid` of a Tinkerforge sensor, with a database section if given."""
    data = {"sid": sid, "interval": 1, "topic": f"sensors/t{sid}", "unit": "K"} | changes
    if database is not None:
        data["database"] = database
    return data


def store(label):
    """A database section that stores the data."""
    return {"enabled": True, "label": label}


class ChannelTests(SimpleTestCase):
    """The channels of a document and their sections."""

    def test_document_channels(self):
        """Entries that are no objects and sids that are not integers are left out. Hosts have no channels."""
        self.assertEqual(list(document_channels({})), [])
        self.assertEqual(list(document_channels({"channels": None})), [])
        entries = [channel(), "invalid", channel(sid="x"), channel(sid=True), channel(sid=3), {"topic": "t"}]
        self.assertEqual([sid for sid, _ in document_channels({"channels": entries})], [0, 3])

    def test_requested_states(self):
        """Channels without a section in the data are None."""
        model = TinkerforgeSensor.model_validate(
            tinkerforge_data(channels=[channel(store(" T ")), channel(sid=1), channel({"label": ""}, sid=2)])
        )
        self.assertEqual(requested_states(model), {0: ChannelState(True, "T"), 1: None, 2: ChannelState()})
        host = str(uuid4())
        generic = GenericSensor.model_validate(generic_data(host))
        self.assertEqual(requested_states(generic), {0: None})
        channels = [{"sid": 4, "topic": "sensors/dmm", "database": {"label": "DMM"}}]
        generic = GenericSensor.model_validate(generic_data(host, channels=channels))
        self.assertEqual(requested_states(generic), {4: ChannelState(False, "DMM")})

    def test_insert_states(self):
        """Every channel gets a section, the default without a row."""
        document = {"channels": [channel(), channel(sid=1)]}
        insert_states(document, {1: ChannelState(True, "H"), 7: ChannelState(True, "X")})
        self.assertEqual(document["channels"][0]["database"], DISABLED)
        self.assertEqual(document["channels"][1]["database"], store("H"))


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


class RowTestCase(TestCase):
    """A repository with a fake sensor data database."""

    def setUp(self):
        self.server = FakeServer()
        self.mongo: mongomock.MongoClient = mongomock.MongoClient()
        self.repository = ConfigRepository(self.mongo, "sensor_config", DataDatabase(self.server.connect))

    def create(self, *channels):
        """Create a Tinkerforge sensor with the given channels."""
        return self.repository.create("tinkerforge-sensors", tinkerforge_data(channels=list(channels)))

    def update(self, document, *channels):
        """Replace the channels of a sensor."""
        data = document | {"channels": list(channels)}
        return self.repository.update("tinkerforge-sensors", document["id"], data, revision=document["_revision"])

    def stored(self):
        """The stored Tinkerforge sensor."""
        return self.mongo["sensor_config"]["Sensor"].find_one()


class RowTests(RowTestCase):  # pylint: disable=too-many-public-methods
    """Every channel of a sensor has a row; the sections are read from and written to the rows."""

    def test_lifecycle(self):
        """Rows are inserted, relabelled, disabled and enabled again, never deleted. The uuid is the document id."""
        sensor = self.create(channel(store("Temperature")), channel(sid=1))
        self.assertEqual(self.server.table(), [(1, "Temperature", True, 0), (2, "", False, 1)])
        self.assertEqual(self.server.rows[0].uuid, UUID(sensor["id"]))
        self.assertEqual(sensor["channels"][0]["database"], store("Temperature"))
        self.assertEqual(sensor["channels"][1]["database"], DISABLED)
        self.assertEqual(sensor["_data_db"], AVAILABLE)
        # The sections are not stored in the configuration database
        self.assertNotIn("database", self.stored()["channels"][0])
        connection = self.server.connections[0]
        self.assertTrue(connection.closed)

        sensor = self.update(sensor, channel({"enabled": False, "label": "Temperature"}), channel(store("H"), sid=1))
        self.assertEqual(self.server.table(), [(1, "Temperature", False, 0), (2, "H", True, 1)])

        # Storing again re-enables the row of the sensor, so the data continues in the same series.
        sensor = self.update(sensor, channel(store("Lab temperature")), channel(store("H"), sid=1))
        self.assertEqual(self.server.table(), [(1, "Lab temperature", True, 0), (2, "H", True, 1)])

        # Unchanged rows are not written.
        self.server.statements.clear()
        sensor = self.update(sensor, channel(store("Lab temperature")), channel(store("H"), sid=1))
        writes = [statement for statement in self.server.statements if not statement.startswith("SELECT")]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("UPDATE sensors SET enabled = false WHERE uuid = %s AND enabled AND NOT"))

        # A removed channel is disabled.
        sensor = self.update(sensor, channel(store("Lab temperature")))
        self.assertEqual(self.server.table(), [(1, "Lab temperature", True, 0), (2, "H", False, 1)])

        self.assertEqual(self.repository.get("tinkerforge-sensors", sensor["id"]), sensor)
        self.repository.delete("tinkerforge-sensors", sensor["id"], revision=sensor["_revision"])
        self.assertEqual(self.server.table(), [(1, "Lab temperature", False, 0), (2, "H", False, 1)])

    def test_rows_are_added_silently(self):
        """A channel without a row gets one, disabled; a channel without a section keeps its row as it is."""
        self.mongo["sensor_config"]["Sensor"].insert_one(
            {
                "_id": Binary.from_uuid(UUID(int=1)),
                "type": "tinkerforge",
                "label": "Old",
                "uid": 1,
                "channels": [channel(), channel(sid=1)],
            }
        )
        self.server.add("Made elsewhere", True, 0, UUID(int=1))
        sensor = self.repository.get("tinkerforge-sensors", str(UUID(int=1)))
        self.assertEqual(sensor["channels"][0]["database"], store("Made elsewhere"))
        self.assertEqual(sensor["channels"][1]["database"], DISABLED)
        self.assertEqual(self.server.table(), [(1, "Made elsewhere", True, 0)])  # Reading writes nothing
        self.repository.update("tinkerforge-sensors", sensor["id"], {"label": "Old"}, partial=True)
        self.assertEqual(self.server.table(), [(1, "Made elsewhere", True, 0), (2, "", False, 1)])

    def test_enabled_row_is_preferred(self):
        """The enabled row is read and updated, even if a newer disabled one exists."""
        sensor = self.create(channel())
        uuid = UUID(sensor["id"])
        self.server.rows[0].label = "Oldest"
        self.server.add("Old", True, 0, uuid)
        self.server.add("Newer", False, 0, uuid)
        sensor = self.repository.get("tinkerforge-sensors", sensor["id"])
        self.assertEqual(sensor["channels"][0]["database"], store("Old"))
        self.update(sensor, channel(store("Current")))
        self.assertEqual(
            self.server.table(), [(1, "Oldest", False, 0), (2, "Current", True, 0), (3, "Newer", False, 0)]
        )

    def test_disabling_disables_every_row_of_the_channel(self):
        """Duplicate enabled rows of a channel are all disabled."""
        sensor = self.create(channel(store("A")))
        self.server.add("B", True, 0, UUID(sensor["id"]))
        sensor = self.repository.get("tinkerforge-sensors", sensor["id"])
        self.update(sensor, channel({"enabled": False, "label": "B"}))
        self.assertEqual(self.server.table(), [(1, "A", False, 0), (2, "B", False, 0)])

    def test_relabelled_while_disabled(self):
        """A channel that stops storing its data can get another label with the same save."""
        sensor = self.create(channel(store("A")))
        self.update(sensor, channel({"enabled": False, "label": "B"}))
        self.assertEqual(self.server.table(), [(1, "B", False, 0)])

    def test_hosts_have_no_rows(self):
        """Hosts have no channels: the sensor data database is not connected."""
        host = self.repository.create("hosts", host_data())
        self.assertNotIn("_data_db", host)
        self.assertNotIn("_data_db", self.repository.get("hosts", host["id"]))
        self.repository.delete("hosts", host["id"])
        self.assertEqual(self.server.connections, [])

    def test_generic_sensor(self):
        """Every channel of a generic sensor has a row with its sid."""
        host = self.repository.create("hosts", host_data())
        channels = [
            {"sid": 0, "topic": "sensors/dmm/v", "database": store("DMM voltage")},
            {"sid": 1, "topic": "sensors/dmm/t"},
        ]
        sensor = self.repository.create("generic-sensors", generic_data(host["id"], channels=channels))
        self.assertEqual(self.server.table(), [(1, "DMM voltage", True, 0), (2, "", False, 1)])
        self.assertEqual([entry["database"] for entry in sensor["channels"]], [store("DMM voltage"), DISABLED])
        stored = self.stored()
        assert stored is not None
        self.assertNotIn("database", stored["channels"][0])
        self.repository.delete("generic-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "DMM voltage", False, 0), (2, "", False, 1)])

    def assert_unavailable(self, reason, configured=True, readable=False):
        """
        A sensor is saved without its rows and, unless ``readable``, read without its sections; ``reason`` says why.
        """
        sensor = self.create(channel(store("T")))
        self.assertEqual(self.mongo["sensor_config"]["Sensor"].count_documents({}), 1)
        self.assertEqual(self.server.rows, [])
        self.assertNotIn("database", sensor["channels"][0])
        self.assertEqual(sensor["_data_db"]["available"], False)
        self.assertEqual(sensor["_data_db"]["configured"], configured)
        self.assertRegex(sensor["_data_db"]["reason"], reason)
        read = self.repository.get("tinkerforge-sensors", sensor["id"])
        self.assertEqual(read["_data_db"], AVAILABLE if readable else sensor["_data_db"])
        with self.assertLogs("configdb.repository", "WARNING"):
            self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.mongo["sensor_config"]["Sensor"].count_documents({}), 0)

    def test_not_configured(self):
        """Without a host, the sensor data database is not configured."""
        self.repository.data_database = DataDatabase(mock.Mock(side_effect=DataDatabaseNotConfigured()))
        self.assert_unavailable("No host of the sensor data database is configured", configured=False)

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
        sensor = self.create(channel(store("T")))
        self.assertRegex(sensor["_data_db"]["reason"], "commit failed")
        self.assertEqual(self.server.rows, [])
        self.server.fail_commit = False
        self.update(sensor, channel(store("T")))
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_failed_write_changes_no_rows(self):
        """If the configuration cannot be written, the rows are not changed."""
        self.create(channel(store("T")))
        with self.assertRaises(DuplicateKey):
            self.create(channel(store("Other")))
        sensor = self.repository.list("tinkerforge-sensors")[0]
        collection = type(self.mongo["sensor_config"]["Sensor"])
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        with mock.patch.object(collection, "delete_one", side_effect=error):
            with self.assertRaises(DatabaseUnavailable):
                self.repository.delete("tinkerforge-sensors", sensor["id"])
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_rows_are_rolled_back(self):
        """If the configuration is not saved, e.g. because it was changed in the meantime, the rows are not either."""
        sensor = self.create(channel(store("T")))
        newer = self.update(sensor, channel(store("T"), unit="°C"))
        with self.assertRaises(RevisionMismatch):
            self.update(sensor, channel(store("Stale")), channel(store("H"), sid=1))
        collection = type(self.mongo["sensor_config"]["Sensor"])
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        with mock.patch.object(collection, "update_one", side_effect=error):
            with self.assertRaises(DatabaseUnavailable):
                self.update(newer, channel({"enabled": False, "label": "T"}))
        self.assertEqual(self.server.table(), [(1, "T", True, 0)])

    def test_revision_and_writer_of_the_rows(self):
        """The revision follows the rows. The user who changed them is known, but not if another client did."""
        self.addCleanup(reset_change_hub)
        users = [get_user_model().objects.create_user(name, password="password") for name in ("alice", "bob")]
        alice, bob = (str(user.pk) for user in users)
        slug = "tinkerforge-sensors"
        sensor = self.create(channel(store("T")))

        def rows():
            return self.repository.get(slug, sensor["id"])["_data_db"]

        def save(user, **changes):
            before = rows()
            saved = self.repository.update(slug, sensor["id"], changes, partial=True, user=user)
            self.assertEqual(saved["_data_db"], rows())
            return saved["_data_db"]["revision"] != before["revision"], rows()["changed_by"]

        self.assertEqual(save(alice, channels=[channel(store("Alice"))]), (True, "alice"))
        # Bob changes something else, or sends the section as it is
        self.assertEqual(save(bob, label="Renamed"), (False, "alice"))
        self.assertEqual(save(bob, channels=[channel(store("Alice"))]), (False, "alice"))
        known = rows()["revision"]
        self.server.rows[0].label = "Script"
        self.assertNotEqual(rows()["revision"], known)
        self.assertIsNone(rows()["changed_by"])
        self.assertEqual(save(bob, label="Renamed again"), (False, None))
        # Based on the old rows
        section = {"channels": [channel(store("Late"))], "_data_db": {"revision": known}}
        with self.assertRaises(RevisionMismatch) as context:
            save(alice, **section)
        self.assertIsNone(context.exception.changed_by)
        self.assertEqual(save(bob, channels=[]), (True, "bob"))  # The row is disabled
        with self.assertRaises(RevisionMismatch) as context:
            save(alice, **section)
        self.assertEqual(context.exception.changed_by, "bob")

    def test_rows_changed_by_another_client(self):
        """A section is only written if the rows are still those the caller has read. Nothing is saved otherwise."""
        sensor = self.create(channel(store("T")), channel(sid=1))
        self.server.rows[1].label = "Script"
        with self.assertRaises(RevisionMismatch) as context:
            self.update(sensor | {"label": "Mine"}, channel(store("Mine")), channel(DISABLED, sid=1))
        self.assertEqual(self.server.table(), [(1, "T", True, 0), (2, "Script", False, 1)])
        self.assertNotEqual(self.stored()["label"], "Mine")
        current = context.exception.document
        self.assertEqual(current["_revision"], sensor["_revision"])
        self.assertNotEqual(current["_data_db"], sensor["_data_db"])
        self.assertEqual(current["channels"][1]["database"], {"enabled": False, "label": "Script"})
        # Based on the current rows, it is saved. The answer has the revision for the next change
        saved = self.update(current, channel(store("Mine")), channel({"label": "Script"}, sid=1))
        self.update(saved, channel(store("Again")), channel(sid=1))
        self.assertEqual(self.server.table(), [(1, "Again", True, 0), (2, "Script", False, 1)])

    def test_row_added_after_comparison(self):
        """A row another client adds for a channel after the comparison is not overwritten: nothing is saved."""
        sensor = self.create(channel(DISABLED))

        def compare(rows):
            self.server.add("Script", True, 0, UUID(sensor["id"]))
            return rows_revision(rows)

        with mock.patch("configdb.datadb.rows_revision", side_effect=compare):
            with self.assertRaises(RevisionMismatch) as context:
                self.update(sensor | {"label": "Mine"}, channel(store("Mine")))
        self.assertEqual(context.exception.document["channels"][0]["database"], store("Script"))
        self.assertNotEqual(self.stored()["label"], "Mine")

    def test_row_added_before_write(self):
        """
        A row another client adds right before the write is refused by the other unique index, of the enabled rows of a
        channel: nothing is saved. Without the revision of the rows, the sensor is saved without its rows.
        """
        sensor = self.create(channel(DISABLED))
        violation = psycopg.errors.UniqueViolation("Another enabled row of the channel")
        with mock.patch("service.tests.fake_postgres.FakeConnection.check_label", side_effect=violation):
            with self.assertRaises(RevisionMismatch):
                self.update(sensor | {"label": "Mine"}, channel(store("Mine")))
            self.assertNotEqual(self.stored()["label"], "Mine")
            saved = self.update(sensor | {"label": "Mine", "_data_db": None}, channel(store("Mine")))
        self.assertFalse(saved["_data_db"]["available"])
        self.assertEqual(self.stored()["label"], "Mine")

    def test_rows_locked_before_compared(self):
        """The rows are locked first: another client cannot change them between the comparison and the write."""
        sensor = self.create(channel(store("T")))
        self.server.statements.clear()
        self.update(sensor, channel(store("Mine")))
        lock, compared = self.server.statements[:2]
        self.assertTrue(lock.endswith("FOR UPDATE"))
        self.assertTrue(compared.startswith("SELECT sensor_sid, label, enabled"))

    def test_rows_not_compared(self):
        """Without a section or the revision of the rows, a change of another client does not matter."""
        sensor = self.create(channel(store("T")))
        self.server.rows[0].label = "Script"
        saved = self.update(sensor, channel(interval=5))
        self.assertEqual(saved["channels"][0]["database"], store("Script"))
        self.update(sensor | saved | {"_data_db": None}, channel(store("Mine")))
        self.assertEqual(self.server.table(), [(1, "Mine", True, 0)])

    def test_list_without_sections(self):
        """The list and the stream do not read the rows."""
        self.create(channel(store("T")))
        connections = len(self.server.connections)
        sensor = self.repository.list("tinkerforge-sensors")[0]
        self.assertNotIn("database", sensor["channels"][0])
        self.assertNotIn("_data_db", sensor)
        self.assertEqual(len(self.server.connections), connections)

    def test_server_fields_ignored(self):
        """``_data_db`` in the data is ignored, except for its revision."""
        sensor = self.create(channel())
        sensor = self.update(sensor | {"_data_db": {"available": False}}, *sensor["channels"])
        self.assertEqual(sensor["_data_db"], AVAILABLE)

    def test_unknown_uuid(self):
        """Rows of other sensors are not changed."""
        self.server.add("Other", True, 0, uuid4())
        self.create(channel(store("T")))
        self.assertEqual(self.server.table(), [(1, "Other", True, 0), (2, "T", True, 0)])


class UniqueLabelTests(RowTestCase):
    """A label is unique among the enabled rows."""

    def refused(self, save):
        """Return the errors of a save that is refused, by the location of the field."""
        rows, documents = self.server.table(), list(self.mongo["sensor_config"]["Sensor"].find())
        with self.assertRaises(ValidationFailed) as context:
            save()
        # Neither the rows nor the configuration were written
        self.assertEqual(self.server.table(), rows)
        self.assertEqual(list(self.mongo["sensor_config"]["Sensor"].find()), documents)
        self.assertEqual({error["type"] for error in context.exception.errors}, {"duplicate_label"})
        return {".".join(map(str, error["loc"])): error["msg"] for error in context.exception.errors}

    def other(self, *channels, **changes):
        """Another Tinkerforge sensor."""
        return tinkerforge_data(uid=2, label="Other", channels=list(channels)) | changes

    def test_other_sensor(self):
        """The label of an enabled channel of another sensor is refused, on create and on update."""
        self.create(channel(), channel(store("lab101_pressure"), sid=1))
        message = 'The database label is already used by channel 1 of the Tinkerforge sensor "Bricklet".'
        channels = [channel(store("lab101_humidity"), sid=4), channel(store(" lab101_pressure "), sid=3)]
        errors = self.refused(lambda: self.repository.create("tinkerforge-sensors", self.other(*channels)))
        self.assertEqual(errors, {"channels.1.database.label": message})
        sensor = self.repository.create("tinkerforge-sensors", self.other())
        errors = self.refused(lambda: self.update(sensor, *channels))
        self.assertEqual(errors, {"channels.1.database.label": message})

    def test_generic_sensor(self):
        """The sensors of all types share the labels: the sensor that has the label is named with its type."""
        host = self.repository.create("hosts", host_data())["id"]
        dmm = {"sid": 2, "topic": "sensors/dmm", "unit": "V", "database": store("lab101_pressure")}
        self.repository.create("generic-sensors", generic_data(host, channels=[dmm]))
        errors = self.refused(lambda: self.create(channel(store("lab101_pressure"))))
        self.assertRegex(errors["channels.0.database.label"], 'channel 2 of the generic sensor "DMM"')
        self.create(channel(store("lab101_humidity")))
        data = generic_data(host, label="Other", channels=[dmm | {"database": store("lab101_humidity")}])
        errors = self.refused(lambda: self.repository.create("generic-sensors", data))
        self.assertRegex(errors["channels.0.database.label"], 'channel 0 of the Tinkerforge sensor "Bricklet"')

    def test_same_sensor(self):
        """Two channels of a sensor cannot store their data with the same label: both are marked."""
        channels = [channel(store("T")), channel(store("T "), sid=1), channel(store("t"), sid=2)]
        errors = self.refused(lambda: self.create(*channels))
        self.assertEqual(
            errors,
            {
                "channels.0.database.label": "The database label is already used by channel 1 of this sensor.",
                "channels.1.database.label": "The database label is already used by channel 0 of this sensor.",
            },
        )
        self.assertEqual(self.server.connections, [])  # Refused before anything is written

    def test_same_sensor_without_data_database(self):
        """The channels of the sensor itself are compared even if the sensor data database is down."""
        self.server.down = True
        self.refused(lambda: self.create(channel(store("T")), channel(store("T"), sid=1)))

    def test_kept_row(self):
        """The row of a channel that is saved without its section keeps its label, which no other channel can take."""
        sensor = self.create(channel(store("T")), channel(sid=1))
        errors = self.refused(lambda: self.update(sensor, channel(), channel(store("T"), sid=1)))
        self.assertEqual(
            errors, {"channels.1.database.label": "The database label is already used by channel 0 of this sensor."}
        )

    def test_allowed(self):
        """Labels are compared as stored. Disabled rows and the rows that the save replaces do not count."""
        sensor = self.create(channel(store("T")), channel(store("H"), sid=1), channel(store("P"), sid=2))
        # The channel itself; two channels that swap their labels; the label of a removed channel
        sensor = self.update(sensor, channel(store("H")), channel(store("T"), sid=1), channel(store("P"), sid=3))
        sensor = self.update(sensor, channel({"enabled": False, "label": "H"}), channel(store("T"), sid=1))
        channels = [
            channel(store("H"), topic="sensors/o0"),
            channel(store("t"), sid=1, topic="sensors/o1"),
            channel({"enabled": False, "label": "T"}, sid=2, topic="sensors/o2"),
        ]
        self.repository.create("tinkerforge-sensors", self.other(*channels))
        labels = sorted(row.label for row in self.server.rows if row.enabled)
        self.assertEqual(labels, ["H", "T", "t"])

    def test_unnamed_and_unknown_sensor(self):
        """A sensor without a label and a row without a sensor are named by their uuid."""
        unnamed = self.repository.create(
            "tinkerforge-sensors", self.other(channel(store("T"), topic="sensors/o0"), label=None)
        )
        unknown = uuid4()
        self.server.add("H", True, 5, unknown)
        errors = self.refused(lambda: self.create(channel(store("T")), channel(store("H"), sid=1)))
        self.assertRegex(errors["channels.0.database.label"], f'channel 0 of the Tinkerforge sensor "{unnamed["id"]}"')
        self.assertRegex(
            errors["channels.1.database.label"],
            f"channel 5 of a sensor that is not in the configuration \\({unknown}\\)",
        )

    def test_sensor_of_another_program(self):
        """A sensor of a type that the web interface does not know is named all the same."""
        foreign = uuid4()
        document = {"_id": Binary.from_uuid(foreign), "type": "modbus", "label": "PLC"}
        self.mongo["sensor_config"]["Sensor"].insert_one(document)
        self.server.add("T", True, 7, foreign)
        errors = self.refused(lambda: self.create(channel(store("T"))))
        self.assertRegex(errors["channels.0.database.label"], 'channel 7 of the sensor "PLC"')

    def test_configuration_database_fails(self):
        """An error of the configuration database while the sensor is looked up is reported as such."""
        self.server.add("T", True, 0, uuid4())
        collection = type(self.mongo["sensor_config"]["Sensor"])
        error = pymongo.errors.ServerSelectionTimeoutError("No servers found")
        with mock.patch.object(collection, "find_one", side_effect=error):
            with self.assertRaises(DatabaseUnavailable):
                self.create(channel(store("T")))

    def test_enabled_in_the_meantime(self):
        """A label that another client enables while the sensor is saved is refused: the sensor is not saved."""
        other = uuid4()

        def enable(statement):
            if statement.startswith("SELECT id, label, enabled") and not self.server.rows:
                self.server.add("T", True, 3, other)

        self.server.on_statement = enable
        with self.assertRaises(ValidationFailed) as context:
            self.create(channel(store("T")), channel(sid=1))
        self.assertRegex(context.exception.errors[0]["msg"], f"channel 3 of a sensor .*{other}")
        self.assertIsNone(self.stored())

    def test_label_free_again(self):
        """A refused label whose row is disabled before it is looked up is refused without naming the row."""
        self.server.add("T", True, 0, uuid4())

        def disable(statement):
            if statement.startswith("SELECT uuid, sensor_sid"):
                self.server.rows[0].enabled = False

        self.server.on_statement = disable
        errors = self.refused(lambda: self.create(channel(store("T"))))
        self.assertRegex(errors["channels.0.database.label"], "another channel")

    def test_other_unique_index(self):
        """Only the index of the labels refuses a sensor: another one is an error of the sensor data database."""

        def refuse(statement):
            if statement.startswith("UPDATE sensors SET label"):
                raise psycopg.errors.UniqueViolation("duplicate key value violates unique constraint")

        self.server.on_statement = refuse
        with self.assertLogs("configdb.repository", "WARNING"):
            sensor = self.create(channel(store("T")))
        self.assertFalse(sensor["_data_db"]["available"])
        self.assertIsNotNone(self.stored())
        self.assertEqual(self.server.rows, [])
