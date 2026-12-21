"""Tests of the backup and restore of the table ``sensors``, with a fake PostgreSQL server."""

import json
from uuid import UUID

from django.test import SimpleTestCase

from configdb.backup import BackupFileError, StaleRestore
from configdb.data_backup import FORMAT, SensorsBackup
from configdb.datadb import DataDatabaseError
from service.tests.fake_postgres import FakeServer

FIRST = UUID("5a7fdfab-3206-4685-bfb6-84beafb86657")
SECOND = UUID("8cab776d-fbaf-41c8-b6ed-e47fc3811783")


class DataBackupTests(SimpleTestCase):
    """A table with three rows and its backup."""

    def setUp(self):
        self.server = FakeServer()
        self.server.add("Temperature", True, 0, FIRST)
        self.server.add("Humidity", True, 1, FIRST)
        self.server.add("Pressure", False, 0, SECOND)
        self.backup = SensorsBackup(self.server.connect)
        self.data = self.backup.export()
        self.body = json.dumps(self.data).encode()
        self.before = self.rows()

    def rows(self):
        """The rows of the table as tuples."""
        return [(row.id, row.label, row.enabled, row.sensor_sid, row.uuid) for row in self.server.rows]

    def edited(self, edit):
        """The backup file after `edit` changed its data."""
        data = json.loads(self.body)
        edit(data)
        return json.dumps(data).encode()

    def section(self, body=None):
        """The ids of the preview by kind of change."""
        (section,) = self.backup.preview(body or self.body)["sections"]
        return {key: [item["id"] for item in section[key]] for key in ("added", "changed", "removed", "kept")} | {
            "unchanged": section["unchanged"]
        }

    def restore(self, body=None):
        """Preview and restore a backup file."""
        body = body or self.body
        return self.backup.restore(body, self.backup.preview(body)["token"])

    def test_export(self):
        """The backup holds all columns of all rows, with values JSON knows."""
        self.assertEqual(self.data["format"], FORMAT)
        self.assertEqual(self.data["columns"], ["id", "label", "enabled", "sensor_sid", "uuid"])
        self.assertEqual(self.data["rows"][0], [1, "Temperature", True, 0, str(FIRST)])
        self.assertEqual(len(self.data["rows"]), 3)

    def test_unchanged(self):
        """A backup of the table as it is changes nothing."""
        preview = self.backup.preview(self.body)
        self.assertEqual(preview["backup"]["created"], self.data["created"])
        self.assertEqual(preview["errors"], [])
        self.assertEqual(self.section(), {"added": [], "changed": [], "removed": [], "kept": [], "unchanged": 3})

    def test_preview(self):
        """Rows that differ are changed, missing ones added, and rows that are not in the backup are kept."""
        self.server.rows[0].label = "Renamed"
        self.server.rows[0].enabled = False
        del self.server.rows[1]
        self.server.add("New", True, 5, SECOND)
        now = self.rows()
        self.assertEqual(
            self.section(), {"added": ["2"], "changed": ["1"], "removed": [], "kept": ["4"], "unchanged": 1}
        )
        (section,) = self.backup.preview(self.body)["sections"]
        self.assertEqual(section["changed"], [{"id": "1", "label": "Temperature", "details": "label, enabled"}])
        self.assertEqual(section["kept"], [{"id": "4", "label": "New"}])
        self.assertEqual(self.rows(), now)

    def test_restore(self):
        """The rows of the backup get their values back, other rows are never removed or changed."""
        self.server.rows[0].label = "Renamed"
        self.server.rows[2].enabled = True
        del self.server.rows[1]
        new = self.server.add("New", True, 5, SECOND)
        self.assertEqual(self.restore(), {"added": 1, "changed": 2})
        self.assertCountEqual(self.rows(), [*self.before, (new.id, "New", True, 5, SECOND)])
        self.assertEqual(self.section()["unchanged"], 3)
        self.assertEqual(self.restore(), {"added": 0, "changed": 0})

    def test_sequence(self):
        """After rows were inserted with their ids, a new row gets an id that is free."""
        self.server.rows.clear()
        self.server.sequence = 0
        self.restore()
        self.assertEqual(self.server.add("New", False, 0, SECOND).id, 4)
        # A sequence beyond the inserted ids only loses the value that was read
        del self.server.rows[0]
        self.restore()
        self.assertEqual(self.server.add("Newer", False, 0, SECOND).id, 6)

    def test_no_sequence(self):
        """An id without a sequence is restored like any other."""
        self.server.rows.clear()
        self.server.sequence_name = None
        self.restore()
        self.assertEqual(self.rows(), self.before)

    def test_columns(self):
        """Columns that are not in the backup keep their values; a column the table does not have is refused."""

        def without_label(data):
            data["columns"].remove("label")
            for row in data["rows"]:
                del row[1]

        self.server.rows[0].label = "Renamed"
        self.server.rows[0].enabled = False
        del self.server.rows[2]
        self.restore(self.edited(without_label))
        self.assertEqual(self.rows()[0], (1, "Renamed", True, 0, FIRST))
        self.assertEqual(self.rows()[2], (3, "", False, 0, SECOND))
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(self.edited(lambda data: data["columns"].__setitem__(1, "colour")))
        self.assertIn("colour", str(raised.exception))

    def test_only_ids(self):
        """A backup of the ids alone changes no row."""

        def only_ids(data):
            data.update(columns=["id"], rows=[[row[0]] for row in data["rows"]])

        self.server.rows[0].label = "Renamed"
        self.assertEqual(self.restore(self.edited(only_ids)), {"added": 0, "changed": 0})

    def test_not_a_backup(self):
        """Files without columns with an id, with rows that do not fit them, or with an id twice, are refused."""
        edits = (
            lambda data: data.pop("columns"),
            lambda data: data.update(columns=["label"], rows=[]),
            lambda data: data.update(columns=["id", "id"], rows=[]),
            lambda data: data.update(columns=["id", 2], rows=[]),
            lambda data: data.pop("rows"),
            lambda data: data["rows"].append([4, "short"]),
            lambda data: data["rows"].append("text"),
            lambda data: data["rows"][0].__setitem__(1, {"nested": 1}),
            lambda data: data["rows"][0].__setitem__(0, "1"),
            lambda data: data["rows"][0].__setitem__(0, True),
            lambda data: data["rows"][0].__setitem__(0, 2),
            lambda data: data.update(format="kraken-config-backup"),
        )
        for index, edit in enumerate(edits):
            with self.subTest(index=index), self.assertRaises(BackupFileError):
                self.backup.preview(self.edited(edit))

    def test_enabled(self):
        """The sensors with an enabled row, of those asked for."""
        other = UUID("fd895d86-a583-449b-ac55-d2cf3d7609b8")
        self.assertEqual(self.backup.enabled([FIRST, SECOND, other]), {FIRST})
        self.server.rows[2].enabled = True
        self.assertEqual(self.backup.enabled([SECOND, other]), {SECOND})

    def test_stale_token(self):
        """Without the token of the preview as it is now, nothing is restored and the new preview is raised."""
        token = self.backup.preview(self.body)["token"]
        self.server.rows[0].label = "Renamed"
        now = self.rows()
        for given in (token, ""):
            with self.subTest(token=given), self.assertRaises(StaleRestore) as raised:
                self.backup.restore(self.body, given)
            self.assertEqual(raised.exception.preview, self.backup.preview(self.body))
        self.assertEqual(self.rows(), now)

    def test_one_transaction(self):
        """If a statement fails, no row is changed."""
        self.server.rows[0].label = "Renamed"
        del self.server.rows[1]
        now = self.rows()
        token = self.backup.preview(self.body)["token"]
        self.server.fail_on = 'INSERT INTO "sensors"'
        with self.assertRaises(DataDatabaseError):
            self.backup.restore(self.body, token)
        self.assertEqual(self.rows(), now)

    def test_database_down(self):
        """An unavailable database is reported."""
        self.server.down = True
        with self.assertRaises(DataDatabaseError):
            self.backup.export()
        with self.assertRaises(DataDatabaseError):
            self.backup.preview(self.body)
