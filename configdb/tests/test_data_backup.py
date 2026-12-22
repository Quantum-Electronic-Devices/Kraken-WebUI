"""Tests of the backup and restore of the table ``sensors``, with a fake PostgreSQL server."""

from unittest import mock
from uuid import UUID

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from configdb.backup import BackupFileError, StaleRestore
from configdb.data_backup import MissingPrivileges, SensorsBackup, decode_field, parse, render, signed
from configdb.datadb import DataDatabaseError
from service.tests.fake_postgres import TYPES, FakeServer

FIRST = UUID("5a7fdfab-3206-4685-bfb6-84beafb86657")
SECOND = UUID("8cab776d-fbaf-41c8-b6ed-e47fc3811783")
CREATED = "2026-12-21T22:05:09Z"
COLUMNS = ["id", "label", "enabled", "sensor_sid", "uuid"]


def script(data, columns=None, version="1.2.3"):
    """A backup with the rows `data`, the text of the COPY."""
    return signed(render(CREATED, version, "sensors", columns or COLUMNS, data.encode()))


class ScriptTests(SimpleTestCase):
    """The script of a backup and its strict reading."""

    def test_render(self):
        """The script loads the rows into a temporary table and makes the table equal to them, in one transaction."""
        text = script(f"1\tTemperature\tt\t0\t{FIRST}\n").decode()
        lines = text.splitlines()
        self.assertEqual(lines[0], "-- kraken-sensors-backup, version 3")
        self.assertIn(f"-- created: {CREATED}", lines)
        self.assertIn("-- columns: id, label, enabled, sensor_sid, uuid", lines)
        statements = [line for line in lines if line and not line.startswith(("--", " "))]
        self.assertEqual(statements[0], "BEGIN;")
        self.assertTrue(statements[2].startswith('COPY kraken_sensors_backup ("id", "label", "enabled", '))
        self.assertEqual(statements[3:5], [f"1\tTemperature\tt\t0\t{FIRST}", "\\."])
        self.assertEqual(statements[-1], "COMMIT;")
        # The rows that are not in the backup go, their measurements first; the comments say so
        self.assertLess(text.index("DELETE FROM sensor_data"), text.index("DELETE FROM sensors"))
        self.assertIn("DELETED", text.split("BEGIN;")[0])
        # The rows are disabled before they are written, written disabled, and enabled at the end
        order = [
            text.index(part) for part in ('SET "enabled" = false', "INSERT INTO sensors", 'SET "enabled" = kraken')
        ]
        self.assertEqual(order, sorted(order))
        self.assertIn('SELECT "id", "label", false, "sensor_sid", "uuid" FROM', text)
        self.assertIn('ON CONFLICT ("id") DO UPDATE SET "label" = EXCLUDED."label", "sensor_sid" = ', text)
        self.assertNotIn('"enabled" = EXCLUDED', text)
        # Without the column of the enabled rows the rows are written at once, without other columns nothing is updated
        plain = script("1\tA\n", ["id", "label"]).decode()
        self.assertNotIn("enabled", plain)
        self.assertIn('ON CONFLICT ("id") DO UPDATE SET "label" = EXCLUDED."label"\n', plain)
        self.assertIn('ON CONFLICT ("id") DO NOTHING;', script("1\n", ["id"]).decode())
        self.assertIn('ON CONFLICT ("id") DO NOTHING;', script("1\tt\n", ["id", "enabled"]).decode())

    def test_parse(self):
        """A script is read back: when and by which version it was made, its columns and its rows as text."""
        data = f"1\tTemp\\\\erature\\tA\\n\\r\\b\\f\\v\tt\t0\t{FIRST}\n22\t\tf\t\\N\t\\N\n"
        backup = parse(script(data))
        self.assertEqual((backup["created"], backup["webui_version"], backup["columns"]), (CREATED, "1.2.3", COLUMNS))
        self.assertEqual(
            backup["rows"],
            {
                1: dict(zip(COLUMNS, ["1", "Temp\\erature\tA\n\r\b\f\v", "t", "0", str(FIRST)])),
                22: dict(zip(COLUMNS, ["22", "", "f", None, None])),
            },
        )
        self.assertEqual(parse(script(""))["rows"], {})
        self.assertEqual(parse(script("5\n7\n", ["id"]))["rows"], {5: {"id": "5"}, 7: {"id": "7"}})

    def test_field(self):
        """Only the escapes the server writes are read."""
        self.assertIsNone(decode_field("\\N"))
        self.assertEqual(decode_field("\\\\N"), "\\N")
        for field in ("\\x41", "\\101", "\\", "a\\"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                decode_field(field)

    def test_changed_statements(self):
        """A signed script whose statements are not exactly those of a backup is refused: nothing of it is ever run."""
        good = render(CREATED, "1.2.3", "sensors", COLUMNS, f"1\tTemperature\tt\t0\t{FIRST}\n".encode())
        self.assertTrue(parse(signed(good)))
        changes = (
            lambda text: text.replace(b"COMMIT;", b"DROP TABLE sensor_data;\nCOMMIT;"),
            lambda text: text + b"DROP TABLE sensor_data;\n",
            lambda text: text.replace(b"BEGIN;", b"BEGIN; DROP TABLE sensor_data;"),
            lambda text: text.replace(b"INSERT INTO sensors", b"INSERT INTO users"),
            lambda text: text.replace(b"DO UPDATE SET", b"DO UPDATE  SET"),
            lambda text: text.replace(b"DELETE FROM sensor_data WHERE", b"DELETE FROM sensor_data; --"),
            lambda text: text.replace(b"NOT IN (SELECT", b"IN (SELECT", 1),
            lambda text: text.replace(b"\\.\n", b"\\.\nDELETE FROM sensors;\n\\.\n"),
            lambda text: text.replace(b' ("id", "label"', b' ("id", "label; DROP TABLE x"'),
            lambda text: text.replace(b"-- columns: id, label", b"-- columns: id, label\nDROP TABLE x; --"),
            lambda text: text.replace(b"-- created: ", b"-- created: 2026\nDROP TABLE x; --"),
            lambda text: text.replace(b"-- web interface: 1.2.3", b"-- web interface: 1\nDROP TABLE x;"),
            lambda text: text.replace(b"-- database: sensors", b"-- database: sensors\nDROP TABLE x;"),
            lambda text: text.replace(b"-- database: sensors", b"-- database: other"),
            lambda text: text.replace(b"-d sensors", b"-d sensors; rm -rf /"),
            lambda text: text.replace(b"FROM stdin;\n", b"FROM stdin; \n"),
            lambda text: text.replace(b"\\.\n", b""),
            lambda text: b"\n" + text,
            lambda text: text.replace(b"version 3", b"version 2"),
            lambda text: text.replace(b"version 3", b"version 12345"),
            lambda text: text.replace(b"sensors-backup", b"config-backup"),
        )
        for index, change in enumerate(changes):
            changed = change(good)
            self.assertNotEqual(changed, good)
            with self.subTest(index=index), self.assertRaises(BackupFileError) as raised:
                parse(signed(changed))
            self.assertNotIn("sign", str(raised.exception))

    def test_signature(self):
        """A script with a changed byte, a changed or no signature, or anything after it is refused."""
        good = script(f"1\tTemperature\tt\t0\t{FIRST}\n")
        unsigned, _, line = good.rpartition(b"-- signature: ")
        self.assertEqual(len(line), 65)
        self.assertEqual(parse(good)["rows"][1]["label"], "Temperature")
        changed = (
            good.replace(b"Temperature", b"Temperaturf"),
            good.replace(b"COMMIT;", b"DROP TABLE sensor_data;\nCOMMIT;"),
            unsigned + b"-- signature: " + bytes([line[0] ^ 1]) + line[1:],
            unsigned + b"-- signature: " + line[:-2] + b"\n",
            unsigned,
            unsigned + b"-- signature: \n",
            unsigned + b"-- signature: " + line.upper(),
            good + b"DROP TABLE sensor_data;\n",
            good + line,
            good[:-1],
            b"",
        )
        for index, body in enumerate(changed):
            with self.subTest(index=index), self.assertRaises(BackupFileError) as raised:
                parse(body)
            self.assertIn("sign", str(raised.exception))

    def test_secret_keys(self):
        """A script signed with a key that was the secret key before is restored, one signed with another key not."""
        good = script("1\tA\tt\t0\t\\N\n")
        with override_settings(SECRET_KEY="new-key", SECRET_KEY_FALLBACKS=[settings.SECRET_KEY]):
            self.assertTrue(parse(good))
            new = script("1\tA\tt\t0\t\\N\n")
            self.assertNotEqual(new, good)
            self.assertTrue(parse(new))
        with override_settings(SECRET_KEY="new-key"), self.assertRaises(BackupFileError):
            parse(good)
        with self.assertRaises(BackupFileError):
            parse(new)

    def test_columns(self):
        """The columns have the id, each once, and names that need no quoting."""
        for columns in (["label"], ["id", "id"], ["id", "la bel"], ["id", "1st"], ["id", ""]):
            with self.subTest(columns=columns), self.assertRaises(BackupFileError):
                parse(script("", columns))

    def test_rows(self):
        """Rows that do not fit the columns, without an integer id of their own or with other escapes are refused."""
        rows = ("1\tA\tt\t0\n", "1\tA\tt\t0\tx\ty\n", "x\tA\tt\t0\t\\N\n", "\\N\tA\tt\t0\t\\N\n", "01\tA\tt\t0\t\\N\n")
        more = (
            "1\tA\tt\t0\t\\N\n1\tB\tt\t0\t\\N\n",
            "1\t\\x41\tt\t0\t\\N\n",
            "1\tA\tt\t0\t\\N\n\n",
            "1\t\xff\tt\t0\t\\N\n",
        )
        for data in (*rows, *more):
            body = signed(render(CREATED, "1", "sensors", COLUMNS, data.encode("latin-1")))
            with self.subTest(data=data), self.assertRaises(BackupFileError):
                parse(body)


class DataBackupTests(SimpleTestCase):  # pylint: disable=too-many-public-methods
    """A table with three rows and its backup."""

    def setUp(self):
        self.server = FakeServer()
        self.server.add("Temperature", True, 0, FIRST)
        self.server.add("Humi\tdity\\", True, 1, FIRST)
        self.server.add("Pressure", False, 0, SECOND)
        self.backup = SensorsBackup(self.server.connect)
        self.created, self.body = self.backup.export()
        self.before = self.rows()

    def rows(self):
        """The rows of the table as tuples."""
        return [(row.id, row.label, row.enabled, row.sensor_sid, row.uuid) for row in self.server.rows]

    def with_rows(self, data, columns=None):
        """A backup made at the same time with other rows."""
        return signed(render(self.created, "1.2.3", "sensors", columns or COLUMNS, data.encode()))

    def section(self, body=None):
        """The ids of the preview by kind of change."""
        (section,) = self.backup.preview(body or self.body)["sections"]
        return {key: [item["id"] for item in section[key]] for key in ("added", "changed", "removed")} | {
            "unchanged": section["unchanged"]
        }

    def restore(self, body=None):
        """Preview and restore a backup file."""
        body = body or self.body
        return self.backup.restore(body, self.backup.preview(body)["token"])

    def test_export(self):
        """The backup is a script with all columns of all rows, as the server writes them."""
        backup = parse(self.body)
        self.assertEqual((backup["created"], backup["columns"]), (self.created, COLUMNS))
        self.assertEqual(list(backup["rows"]), [1, 2, 3])
        self.assertEqual(backup["rows"][2], dict(zip(COLUMNS, ["2", "Humi\tdity\\", "t", "1", str(FIRST)])))
        self.assertIn(f"\n3\tPressure\tf\t0\t{SECOND}\n\\.\n".encode(), self.body)

    def test_command(self):
        """The script says how it is restored without the web interface: with its own file and the database."""
        self.server.database = "lab_data"
        created, body = self.backup.export()
        name = f"kraken-sensors-{created.replace('-', '').replace(':', '')}.sql.gz"
        self.assertIn(f"\n--     gunzip -c {name} | psql -v ON_ERROR_STOP=1 -d lab_data\n".encode(), body)
        self.assertEqual(self.section(body)["unchanged"], 3)
        # The comments are a part of the script that is checked
        with self.assertRaises(BackupFileError):
            parse(signed(body.rpartition(b"-- signature: ")[0].replace(b"-d lab_data", b"-d lab_data; rm -rf /")))

    def test_unsupported_database(self):
        """No backup is made of a database whose name could change the command."""
        self.server.database = "lab; rm -rf /"
        with self.assertRaises(BackupFileError) as raised:
            self.backup.export()
        self.assertIn("lab; rm", str(raised.exception))

    def test_unsupported_column(self):
        """No backup is made of a table with a column whose name could change the script."""
        with mock.patch.dict(TYPES, {"la\nbel": "text"}), self.assertRaises(BackupFileError) as raised:
            self.backup.export()
        self.assertIn("la\\nbel", str(raised.exception))

    def test_unchanged(self):
        """A backup of the table as it is changes nothing."""
        preview = self.backup.preview(self.body)
        self.assertEqual(preview["backup"]["created"], self.created)
        self.assertEqual(preview["errors"], [])
        self.assertEqual(self.section(), {"added": [], "changed": [], "removed": [], "unchanged": 3})

    def test_preview(self):
        """Rows that differ are changed, missing ones added, and rows that are not in the backup removed."""
        self.server.rows[0].label = "Renamed"
        self.server.rows[0].enabled = False
        del self.server.rows[1]
        self.server.add("New", True, 5, SECOND)
        self.server.add("Unused", False, 6, SECOND)
        self.server.measurements = {1: 7, 4: 1200}
        now = self.rows()
        self.assertEqual(self.section(), {"added": ["2"], "changed": ["1"], "removed": ["4", "5"], "unchanged": 1})
        preview = self.backup.preview(self.body)
        (section,) = preview["sections"]
        self.assertEqual(section["changed"], [{"id": "1", "label": "Temperature", "details": "label, enabled"}])
        self.assertEqual(
            section["removed"],
            [
                {"id": "4", "label": "New", "details": "1200 measurements"},
                {"id": "5", "label": "Unused", "details": "0 measurements"},
            ],
        )
        self.assertEqual(preview["deletes"], {"rows": 2, "measurements": 1200})
        self.assertEqual((self.rows(), self.server.measurements), (now, {1: 7, 4: 1200}))
        self.server.measurements[5] = 1
        self.assertEqual(self.backup.preview(self.body)["sections"][0]["removed"][1]["details"], "1 measurement")

    def test_restore(self):
        """Afterwards the table has exactly the rows of the backup: the others are deleted with their measurements."""
        self.server.rows[0].label = "Renamed"
        self.server.rows[2].enabled = True
        del self.server.rows[1]
        self.server.add("New", True, 5, SECOND)
        self.server.add("Unused", False, 6, SECOND)
        self.server.measurements = {1: 7, 4: 1200}
        self.assertEqual(self.restore(), {"added": 1, "changed": 2, "removed": 2, "measurements": 1200})
        self.assertCountEqual(self.rows(), self.before)
        self.assertEqual(self.server.measurements, {1: 7})
        self.assertEqual(self.section()["unchanged"], 3)
        self.assertEqual(self.restore(), {"added": 0, "changed": 0, "removed": 0, "measurements": 0})

    def test_exchanged_labels(self):
        """Enabled rows that exchanged their labels since the backup get them back, despite the unique index."""
        first, second = self.server.rows[:2]
        first.label, second.label = second.label, first.label
        self.assertEqual(self.section()["changed"], ["1", "2"])
        self.assertEqual(self.restore()["changed"], 2)
        self.assertEqual(self.rows(), self.before)

    def test_label_of_a_new_row(self):
        """A row added since the backup may have the label of a row the backup enables: it is deleted first."""
        self.server.rows[0].enabled = False
        self.server.add("Temperature", True, 5, SECOND)
        self.server.rows[2].label = "Humi\tdity\\"
        self.server.rows[1].enabled = False
        self.assertEqual(self.section(), {"added": [], "changed": ["1", "2", "3"], "removed": ["4"], "unchanged": 0})
        self.restore()
        self.assertEqual(self.rows(), self.before)

    def test_backup_against_the_index(self):
        """A backup with one label for two enabled rows is refused in the preview: the error names row and label."""
        body = self.with_rows(f"1\tSame\tt\t0\t{FIRST}\n2\tSame\tt\t1\t{FIRST}\n9\tSame\tt\t1\t{FIRST}\n")
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(body)
        self.assertIn("row 2 ", str(raised.exception))
        self.assertIn("(Same)", str(raised.exception))
        with self.assertRaises(BackupFileError):
            self.backup.restore(body, "token")
        self.assertEqual(self.rows(), self.before)
        # A new row with the label of an enabled one is refused as well, when it is enabled
        body = self.with_rows(f"1\tTemperature\tt\t0\t{FIRST}\n9\tTemperature\tt\t1\t{FIRST}\n")
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(body)
        self.assertIn("row 9 ", str(raised.exception))

    def test_privileges(self):
        """A restore that deletes rows needs the privileges for it, and says so in the preview already."""
        self.server.add("New", True, 5, SECOND)
        self.server.measurements = {4: 3}
        now = self.rows()
        for missing in ("may_delete", "may_delete_data"):
            setattr(self.server, missing, False)
            with self.subTest(missing=missing):
                with self.assertRaises(MissingPrivileges) as raised:
                    self.backup.preview(self.body)
                self.assertIn("DELETE", str(raised.exception))
                self.assertIn("1 row ", str(raised.exception))
                with self.assertRaises(MissingPrivileges):
                    self.backup.restore(self.body, "token")
            setattr(self.server, missing, True)
        self.assertEqual((self.rows(), self.server.measurements), (now, {4: 3}))
        # Nothing to delete: nothing more is needed
        del self.server.rows[3]
        self.server.rows[0].label = "Renamed"
        self.server.may_delete = self.server.may_delete_data = False
        self.assertEqual(self.restore()["changed"], 1)

    def test_no_table_of_measurements(self):
        """Without a table of measurements the rows are deleted all the same."""
        self.server.add("New", True, 5, SECOND)
        self.server.has_data_table = self.server.may_delete_data = False
        self.assertEqual(self.backup.preview(self.body)["deletes"], {"rows": 1, "measurements": 0})
        self.assertEqual(self.restore(), {"added": 0, "changed": 0, "removed": 1, "measurements": 0})
        self.assertEqual(self.rows(), self.before)

    def test_token_and_measurements(self):
        """The token is of the rows: one more row to delete is a change, more measurements of one are none."""
        self.server.add("New", True, 5, SECOND)
        self.server.measurements = {4: 3}
        token = self.backup.preview(self.body)["token"]
        self.server.measurements[4] = 5
        self.assertEqual(self.backup.preview(self.body)["token"], token)
        self.server.add("Newer", False, 6, SECOND)
        with self.assertRaises(StaleRestore) as raised:
            self.backup.restore(self.body, token)
        self.assertEqual(raised.exception.preview["deletes"], {"rows": 2, "measurements": 5})
        self.assertEqual(len(self.server.rows), 5)
        del self.server.rows[4]
        self.assertEqual(self.backup.restore(self.body, token)["measurements"], 5)

    def test_null(self):
        """A value that is null in the backup is null again."""
        self.server.rows[0].uuid = None
        _, body = self.backup.export()
        self.server.rows[0].uuid = SECOND
        self.restore(body)
        self.assertIsNone(self.server.rows[0].uuid)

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
        self.server.rows[0].label = "Renamed"
        self.server.rows[0].enabled = False
        del self.server.rows[2]
        columns = ["id", "enabled", "sensor_sid", "uuid"]
        self.restore(self.with_rows(f"1\tt\t0\t{FIRST}\n2\tt\t1\t{FIRST}\n3\tf\t0\t{SECOND}\n", columns))
        self.assertEqual(self.rows()[0], (1, "Renamed", True, 0, FIRST))
        self.assertEqual(self.rows()[2], (3, "", False, 0, SECOND))
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(self.with_rows("1\tred\n", ["id", "colour"]))
        self.assertIn("colour", str(raised.exception))

    def test_without_the_enabled_column(self):
        """A backup without the column of the enabled rows writes the rows as they are."""
        self.server.rows[0].label = "Renamed"
        del self.server.rows[2]
        body = self.with_rows("1\tTemperature\n2\tOther\n3\tPressure\n", ["id", "label"])
        self.assertEqual(self.restore(body), {"added": 1, "changed": 2, "removed": 0, "measurements": 0})
        self.assertEqual(
            [(row.label, row.enabled) for row in self.server.rows[:2]], [("Temperature", True), ("Other", True)]
        )

    def test_only_ids(self):
        """A backup of the ids alone changes no row, and one of the ids and the enabled rows only those."""
        self.server.rows[0].label = "Renamed"
        counts = {"added": 0, "changed": 0, "removed": 0, "measurements": 0}
        self.assertEqual(self.restore(self.with_rows("1\n2\n3\n", ["id"])), counts)
        self.assertEqual(self.restore(self.with_rows("1\tf\n2\tt\n3\tt\n", ["id", "enabled"]))["changed"], 2)
        self.assertEqual(
            [(row.label, row.enabled) for row in self.server.rows[::2]], [("Renamed", False), ("Pressure", True)]
        )

    def test_values_of_other_types(self):
        """A value that is none of the type of its column is refused in the preview, and the error names the row."""
        rest = f"2\tHumidity\tt\t1\t{FIRST}\n3\tPressure\tf\t0\t{SECOND}\n"
        for data in (f"1\tA\tmaybe\t0\t{FIRST}\n", f"9\tA\tt\tzero\t{FIRST}\n", "9\tA\tt\t0\tno-uuid\n"):
            with self.subTest(data=data), self.assertRaises(BackupFileError) as raised:
                self.backup.preview(self.with_rows(data + rest))
            self.assertIn(f"row {data[0]} ", str(raised.exception))
        self.assertEqual(self.rows(), self.before)

    def test_not_a_backup(self):
        """A file that is no script of a backup is refused, also while the database is down."""
        self.server.down = True
        for body in (b"", b"{}", self.body + b"DROP TABLE sensors;\n"):
            with self.subTest(length=len(body)), self.assertRaises(BackupFileError):
                self.backup.preview(body)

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
