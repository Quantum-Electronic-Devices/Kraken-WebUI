"""Tests of the backup and restore of the configuration database, with an in-memory MongoDB."""

import io
import json
import tarfile
import zlib
from datetime import UTC, datetime, timedelta, timezone
from unittest import mock
from uuid import uuid4

import bson
import pymongo.errors
from bson import Binary, Int64
from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings

from configdb.backup import (
    ABOUT,
    FORMAT,
    MIGRATIONS_LOG,
    README,
    SIGNATURE,
    VERSION,
    BackupFileError,
    ConfigBackup,
    FileTooLarge,
    InvalidDocuments,
    StaleRestore,
    compress,
    decompress,
    dump,
    filename,
    parse_file,
    run_transaction,
    signed_archive,
    timestamp,
    write_archive,
)
from configdb.changes import lookup_writer, reset_change_hub
from configdb.datadb import DataDatabaseError, DataDatabaseNotConfigured
from configdb.repository import DatabaseRefused, DatabaseUnavailable, DocumentNotFound, compute_revision

from .fixtures import generic_data, host_data, labnode_data, make_repository, tinkerforge_data

COLLECTIONS = ("SensorHost", "Sensor")
SUFFIXES = (".bson", ".metadata.json")
OPTIONS: CodecOptions = CodecOptions(uuid_representation=UuidRepresentation.STANDARD)
USER = "5f0c2a9e-7b1d-4c3e-9a8f-1e2d3c4b5a61"


def content(archive, member):
    """The content of a file of a tar archive."""
    file = archive.extractfile(member)
    assert file is not None
    return file.read()


def without_transaction(client, callback):  # pylint: disable=unused-argument
    """Run the callback without a session: the in-memory MongoDB has no transactions."""
    return callback(None)


def stored(repository):
    """The documents of both collections as stored, by collection."""
    return {name: list(repository.database[name].find({})) for name in ("SensorHost", "Sensor")}


class FileTests(SimpleTestCase):
    """The header and the name of a backup file."""

    def test_timestamp(self):
        """Times are written in UTC."""
        local = datetime(2026, 12, 21, 23, 5, 9, tzinfo=timezone(timedelta(hours=1)))
        self.assertEqual(timestamp(local), "2026-12-21T22:05:09Z")
        now = datetime.strptime(timestamp(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        self.assertLess(abs(datetime.now(UTC) - now), timedelta(minutes=1))

    def test_filename(self):
        """The name carries the time without the characters a file system may refuse."""
        self.assertEqual(
            filename("kraken-config", "2026-12-21T22:05:09Z", ".tar.gz"), "kraken-config-20261221T220509Z.tar.gz"
        )

    def test_dump(self):
        """A JSON file of a backup is indented, in UTF-8, with the keys in their order and a line break at its end."""
        data = {"zulu": 1, "alpha": {"unit": "°C", "bravo": [1, 2]}}
        text = dump(data)
        self.assertEqual(json.loads(text), data)
        self.assertEqual(list(json.loads(text)), ["zulu", "alpha"])
        self.assertIn('\n  "alpha": {\n    "unit": "°C",'.encode(), text)
        self.assertTrue(text.endswith(b"}\n"))

    def test_compression(self):
        """A compressed backup is read back, a plain one as it is; the same text always gives the same file."""
        text = dump({"rows": list(range(1000))})
        compressed = compress(text)
        self.assertLess(len(compressed), len(text))
        self.assertEqual(decompress(compressed, None), text)
        self.assertEqual(decompress(compressed, len(text)), text)
        self.assertEqual(decompress(text, None), text)
        with mock.patch("time.time", return_value=1e9):
            self.assertEqual(compress(text), compressed)

    def test_decompression_limit(self):
        """A file that grows beyond the limit is not decompressed further."""
        bomb = compress(bytes(50 * 1024 * 1024))
        sizes = []
        create = zlib.decompressobj

        class Counting:
            """A decompressor that notes the size of every piece it returns."""

            def __init__(self, **options):
                self.inner = create(**options)

            def decompress(self, data, max_length):
                """Decompress a piece."""
                piece = self.inner.decompress(data, max_length)
                sizes.append(len(piece))
                return piece

            def __getattr__(self, name):
                return getattr(self.inner, name)

        with mock.patch("configdb.backup.zlib.decompressobj", Counting), self.assertRaises(FileTooLarge):
            decompress(bomb, 100_000)
        self.assertLess(sum(sizes), 200_000)
        text = dump({"a": 1})
        with self.assertRaises(FileTooLarge):
            decompress(compress(text), len(text) - 1)

    def test_damaged_compression(self):
        """A compressed file that is damaged or cut off is no backup."""
        compressed = compress(dump({"rows": list(range(1000))}))
        for body in (compressed[:10] + bytes(30) + compressed[40:], compressed[:-10], compressed[:2]):
            with self.subTest(length=len(body)), self.assertRaises(BackupFileError):
                decompress(body, None)

    def test_archive(self):
        """An archive holds its files in the order of their paths, and the same files and time give the same bytes."""
        files = {"b/two.bson": b"22", "about.json": b"{}", "b/one.bson": b""}
        body = write_archive(files, "2026-12-21T22:05:09Z")
        self.assertEqual(write_archive(dict(reversed(files.items())), "2026-12-21T22:05:09Z"), body)
        self.assertNotEqual(write_archive(files, "2026-12-21T22:05:10Z"), body)
        with tarfile.open(fileobj=io.BytesIO(body)) as archive:
            members = archive.getmembers()
            self.assertEqual([member.name for member in members], ["about.json", "b/one.bson", "b/two.bson"])
            self.assertEqual(content(archive, members[2]), b"22")
        self.assertEqual(
            {member.mtime for member in members}, {datetime(2026, 12, 21, 22, 5, 9, tzinfo=UTC).timestamp()}
        )

    def test_parse_file(self):
        """Only a JSON object with the format and its version is a backup."""
        good = {"format": FORMAT, "version": VERSION, "more": 1}
        self.assertEqual(parse_file(json.dumps(good).encode()), good)
        others = [json.dumps(good | change).encode() for change in ({"format": "other"}, {"version": VERSION + 1})]
        for body in (b"{", b"[]", b"\xff", *others):
            with self.subTest(body=body), self.assertRaises(BackupFileError):
                parse_file(body)


class TransactionTests(SimpleTestCase):
    """The transaction of a MongoDB client."""

    def test_run_transaction(self):
        """The callback runs in a transaction of a session, which is ended."""
        client = mock.MagicMock()
        session = client.start_session.return_value.__enter__.return_value
        session.with_transaction.side_effect = lambda callback: callback(session)
        self.assertEqual(run_transaction(client, lambda given: (given, 1)), (session, 1))
        client.start_session.return_value.__exit__.assert_called_once()

    def test_unreachable_database_is_not_retried(self):
        """A database that cannot be reached ends the transaction, although pymongo retries transient errors."""

        def with_transaction(callback):
            for _ in range(3):  # Like pymongo, which goes on for two minutes
                try:
                    return callback(session)
                except pymongo.errors.PyMongoError as exc:
                    if not exc.has_error_label("TransientTransactionError"):
                        raise
            raise AssertionError("retried")

        def attempt(error):
            attempts.append(error)
            error._add_error_label("TransientTransactionError")  # pylint: disable=protected-access
            raise error

        client = mock.MagicMock()
        session = client.start_session.return_value.__enter__.return_value
        session.with_transaction.side_effect = with_transaction
        attempts: list[Exception] = []
        unreachable = pymongo.errors.ServerSelectionTimeoutError("no server")
        with self.assertRaises(pymongo.errors.ServerSelectionTimeoutError) as raised:
            run_transaction(client, lambda _: attempt(unreachable))
        self.assertIs(raised.exception, unreachable)
        self.assertEqual(len(attempts), 1)
        # Another transient error is left to pymongo
        attempts.clear()
        with self.assertRaisesMessage(AssertionError, "retried"):
            run_transaction(client, lambda _: attempt(pymongo.errors.OperationFailure("write conflict")))
        self.assertEqual(len(attempts), 3)


class BackupTestCase(TestCase):  # pylint: disable=too-many-instance-attributes  # The documents of the database
    """A database with two hosts and three sensors, and its backup."""

    def setUp(self):
        self.repository = make_repository()
        self.backup = ConfigBackup(self.repository.client, "sensor_config", without_transaction)
        self.addCleanup(reset_change_hub)
        self.host = self.repository.create("hosts", host_data())
        self.other = self.repository.create("hosts", host_data(hostname="192.0.2.2", label="Other"))
        self.generic = self.repository.create("generic-sensors", generic_data(self.host["id"]))
        self.bricklet = self.repository.create("tinkerforge-sensors", tinkerforge_data())
        self.labnode = self.repository.create("labnode-sensors", labnode_data())
        self.created, self.body = self.backup.export()
        self.before = stored(self.repository)

    @staticmethod
    def files(body):
        """The files of a backup archive by path."""
        with tarfile.open(fileobj=io.BytesIO(body)) as archive:
            return {member.name: content(archive, member) for member in archive}

    def data(self, body=None):
        """What a backup says about itself, with the documents of its collections as lists."""
        files = self.files(body or self.body)
        collections = {name: bson.decode_all(files[f"sensor_config/{name}.bson"], OPTIONS) for name in COLLECTIONS}
        return json.loads(files[ABOUT]) | {"collections": collections}

    def edited(self, edit):
        """The backup archive after `edit` changed its data, see :meth:`data`."""
        data = self.data()
        edit(data)
        files = self.files(self.body)
        for name, documents in data.pop("collections").items():
            files[f"sensor_config/{name}.bson"] = b"".join(
                bson.encode(item, codec_options=OPTIONS) for item in documents
            )
        del files[SIGNATURE]
        return signed_archive(files | {ABOUT: json.dumps(data).encode()}, self.created)

    def with_files(self, edit):
        """The backup archive after `edit` changed its files by path, signed again."""
        files = self.files(self.body)
        del files[SIGNATURE]
        edit(files)
        return signed_archive(files, self.created)

    def tampered(self, edit):
        """The backup archive after `edit` changed its files by path, with the signature it had."""
        files = self.files(self.body)
        edit(files)
        return write_archive(files, self.created)

    def sections(self, body=None):
        """The ids of the preview by collection and kind of change."""
        preview = self.backup.preview(body or self.body)
        return {
            section["title"]: {key: [item["id"] for item in section[key]] for key in ("added", "changed", "removed")}
            | {"unchanged": section["unchanged"]}
            for section in preview["sections"]
        }

    def restore(self, body=None):
        """Preview and restore a backup file."""
        body = body or self.body
        return self.backup.restore(body, self.backup.preview(body)["token"], USER)


class ExportTests(BackupTestCase):
    """The backup file."""

    def test_export(self):
        """The backup is a dump of both collections: the documents as stored and the indexes, and says what it is."""
        self.repository.database["SensorHost"].create_index(
            [("hostname", 1), ("port", 1)], unique=True, partialFilterExpression={"enabled": True}
        )
        created, body = self.backup.export()
        files = self.files(body)
        directory = "sensor_config"
        self.assertEqual(
            list(files),
            [
                README,
                ABOUT,
                SIGNATURE,
                *(f"{directory}/{name}{suffix}" for name in ("Sensor", "SensorHost") for suffix in SUFFIXES),
            ],
        )
        about = json.loads(files[ABOUT])
        self.assertEqual((about["format"], about["created"], about["database"]), (FORMAT, created, directory))
        self.assertIsNone(about["schema_migration"])
        for name, documents in self.before.items():
            raw = b"".join(bson.encode(document) for document in documents)
            self.assertEqual(files[f"{directory}/{name}.bson"], raw)
        metadata = json.loads(files[f"{directory}/SensorHost.metadata.json"])
        self.assertEqual((metadata["collectionName"], metadata["type"]), ("SensorHost", "collection"))
        index = next(index for index in metadata["indexes"] if index["name"] != "_id_")
        self.assertEqual(index["key"], {"hostname": {"$numberInt": "1"}, "port": {"$numberInt": "1"}})
        self.assertEqual((index["unique"], index["partialFilterExpression"]), (True, {"enabled": True}))

    def test_readme(self):
        """The archive says how it is restored without the web interface: with its own file and the database."""
        backup = ConfigBackup(self.repository.client, "lab_config", without_transaction)
        self.repository.database.client["lab_config"][MIGRATIONS_LOG].insert_one(
            {"name": "2026-02-01T000000Z_new", "is_current": True}
        )
        created, body = backup.export()
        text = self.files(body)[README].decode()
        name = f"kraken-config-{created.replace('-', '').replace(':', '')}.tar.gz"
        self.assertIn(f"\n    mkdir dump && tar -xzf {name} -C dump\n", text)
        self.assertIn("\n    mongorestore --drop --nsInclude='lab_config.*' dump\n", text)
        self.assertIn("--nsFrom='lab_config.*' --nsTo='<name>.*'", text)
        self.assertIn("2026-02-01T000000Z_new", text)
        self.assertIn(created, text)
        self.assertIn("initial", self.files(self.body)[README].decode())

    def test_same_archive(self):
        """The same documents give the same archive, but for the time it is made."""
        with mock.patch("configdb.backup.timestamp", return_value=self.created):
            self.assertEqual(self.backup.export(), (self.created, self.body))

    def test_index_error(self):
        """An error of the database while the indexes are read is classified."""
        error = pymongo.errors.ServerSelectionTimeoutError("down")
        with mock.patch.object(self.backup, "_indexes", side_effect=error), self.assertRaises(DatabaseUnavailable):
            self.backup.export()

    def test_schema_migration(self):
        """The backup names the schema migration the database is on."""
        log = self.repository.database[MIGRATIONS_LOG]
        log.insert_many(
            [
                {"name": "2026-01-01T000000Z_old", "is_current": False},
                {"name": "2026-02-01T000000Z_new", "is_current": True},
            ]
        )
        self.assertEqual(self.data(self.backup.export()[1])["schema_migration"], "2026-02-01T000000Z_new")

    def test_invalid_documents(self):
        """No backup is made of a database with an invalid document: it could not be restored. The error names it."""
        hosts = self.repository.database["SensorHost"]
        hosts.update_one({"label": "Other"}, {"$set": {"port": 70000}})
        with self.assertRaises(InvalidDocuments) as raised:
            self.backup.export()
        [error] = raised.exception.errors
        self.assertEqual((error["section"], error["id"], error["label"]), ("Sensor hosts", self.other["id"], "Other"))
        self.assertTrue(error["messages"][0].startswith("port: "))
        self.assertIn("1 document ", str(raised.exception))
        # Documents that share the value of a unique index are invalid as well
        hosts.update_one({"label": "Other"}, {"$set": {"port": 1234, "hostname": "192.0.2.1"}})
        self.repository.database["Sensor"].update_one({"label": "DMM"}, {"$set": {"type": "abacus"}})
        with self.assertRaises(InvalidDocuments) as raised:
            self.backup.export()
        self.assertEqual({error["label"] for error in raised.exception.errors}, {"Other", "DMM"})
        self.assertIn("2 documents ", str(raised.exception))

    def test_database_error(self):
        """An error of the database is classified."""
        backup = ConfigBackup(
            self.repository.client,
            "sensor_config",
            mock.Mock(side_effect=pymongo.errors.ServerSelectionTimeoutError("down")),
        )
        with self.assertRaises(DatabaseUnavailable):
            backup.export()


class PreviewTests(BackupTestCase):
    """What a restore would change."""

    def test_unchanged(self):
        """A backup of the database as it is changes nothing."""
        preview = self.backup.preview(self.body)
        self.assertEqual(preview["errors"], [])
        self.assertTrue(preview["token"])
        self.assertEqual(preview["backup"]["created"], self.created)
        empty: dict[str, object] = {"added": [], "changed": [], "removed": []}
        self.assertEqual(
            self.sections(), {"Sensor hosts": empty | {"unchanged": 2}, "Sensors": empty | {"unchanged": 3}}
        )
        self.assertEqual(stored(self.repository), self.before)

    def test_changes(self):
        """Documents created since are removed, deleted ones added and edited ones changed. Nothing is written."""
        new = self.repository.create("hosts", host_data(port=5))
        self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
        self.repository.delete("tinkerforge-sensors", self.bricklet["id"])
        now = stored(self.repository)
        sections = self.sections()
        self.assertEqual(
            sections["Sensor hosts"],
            {"added": [], "changed": [self.other["id"]], "removed": [new["id"]], "unchanged": 1},
        )
        self.assertEqual(sections["Sensors"]["added"], [self.bricklet["id"]])
        self.assertEqual(sections["Sensors"]["unchanged"], 2)
        changed = self.backup.preview(self.body)["sections"][0]["changed"][0]
        self.assertEqual((changed["label"], changed["details"]), ("Other", "date_modified, label"))
        self.assertEqual(stored(self.repository), now)

    def test_token(self):
        """The token belongs to the file and to the documents of the database."""
        token = self.backup.preview(self.body)["token"]
        self.assertEqual(self.backup.preview(self.body)["token"], token)
        other = self.edited(lambda data: data.update(created="2026-01-01T00:00:00Z"))
        self.assertNotEqual(self.backup.preview(other)["token"], token)
        self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
        self.assertNotEqual(self.backup.preview(self.body)["token"], token)

    def test_number_types(self):
        """A number stored as another type is a change, the order of the fields is none."""
        self.repository.database["SensorHost"].update_one({"hostname": "192.0.2.2"}, {"$set": {"port": Int64(1234)}})
        self.assertEqual(self.sections()["Sensor hosts"]["changed"], [self.other["id"]])
        raw = self.repository.database["SensorHost"].find_one({"hostname": "192.0.2.1"})
        self.repository.database["SensorHost"].replace_one({"_id": raw["_id"]}, dict(reversed(raw.items())))
        self.assertEqual(self.sections()["Sensor hosts"]["changed"], [self.other["id"]])

    def test_not_a_backup(self):
        """Only an archive with the file about the backup and the files of both collections in one directory is one."""

        def link(files):
            files["sensor_config/Sensor.bson"] = files[ABOUT]

        edits = (
            lambda files: files.pop(ABOUT),
            lambda files: files.pop("sensor_config/Sensor.bson"),
            lambda files: files.pop("sensor_config/SensorHost.metadata.json"),
            lambda files: files.update({"sensor_config/migrations_log.bson": b""}),
            lambda files: files.update({"../Sensor.bson": b""}),
            lambda files: files.update({"sensor_config/more/Sensor.bson": files.pop("sensor_config/Sensor.bson")}),
            lambda files: files.update({"other/Sensor.bson": files.pop("sensor_config/Sensor.bson")}),
            lambda files: files.update({f"sensor_config/{ABOUT}": files.pop(ABOUT)}),
            lambda files: files.update({"Sensor.bson": files.pop("sensor_config/Sensor.bson")}),
            lambda files: files.update({ABOUT: b"[]"}),
            lambda files: files.update({"sensor_config/Sensor.bson": b"\x05\x00\x00"}),
            link,
        )
        for index, edit in enumerate(edits):
            with self.subTest(index=index), self.assertRaises(BackupFileError):
                self.backup.preview(self.with_files(edit))
        for body in (b"", b"no archive", self.body[:700], compress(self.body)):
            with self.subTest(length=len(body)), self.assertRaises(BackupFileError):
                self.backup.preview(body)

    def test_archive_entries(self):
        """Links, a file twice and other entries are refused; directories and another name of the database are fine."""

        def archive(*members):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as output:
                for name, entry_type, data in members:
                    info = tarfile.TarInfo(name)
                    info.type, info.size, info.linkname = entry_type, len(data), "kraken-backup.json"
                    output.addfile(info, io.BytesIO(data))
            return buffer.getvalue()

        files = [
            (path.replace("sensor_config/", "./lab/"), tarfile.REGTYPE, data)
            for path, data in self.files(self.body).items()
        ]
        renamed = archive(("./lab", tarfile.DIRTYPE, b""), *files)
        twice = next(file for file in files if file[0] == "./lab/Sensor.bson")
        self.assertEqual(self.sections(renamed), self.sections())
        for extra in (("lab/Sensor.bson", tarfile.SYMTYPE, b""), ("lab/Sensor.bson", tarfile.LNKTYPE, b""), twice):
            with self.subTest(extra=extra[:2]), self.assertRaises(BackupFileError) as raised:
                self.backup.preview(archive(extra, *files))
            self.assertIn("Sensor.bson", str(raised.exception))

    def test_dump_of_mongodump(self):
        """A dump without the signature is refused, and the error says what is missing."""

        def dump_only(files):
            del files[ABOUT], files[SIGNATURE]

        for edit in (dump_only, lambda files: files.pop(SIGNATURE)):
            with self.assertRaises(BackupFileError) as raised:
                self.backup.preview(self.tampered(edit))
            self.assertIn(SIGNATURE, str(raised.exception))

    def test_changed_files(self):
        """An archive with one byte of any file changed, or with files left out or exchanged, is not as signed."""

        def change(files, path):
            files[path] = files[path][:-2] + bytes([files[path][-2] ^ 1]) + files[path][-1:]

        def remove(files, path):
            del files[path]

        def exchange(files, path):
            other = path.replace("Sensor.", "SensorHost.")
            files[path], files[other] = files[other], files[path]

        for path in self.files(self.body):
            edits = [change]
            if path != SIGNATURE:
                edits.append(remove)
            if "Sensor." in path:
                edits.append(exchange)
            for edit in edits:
                with self.subTest(path=path, edit=edit.__name__), self.assertRaises(BackupFileError):
                    self.backup.preview(self.tampered(lambda files, edit=edit, path=path: edit(files, path)))
        for signature in (b"", b"[]", b'{"signature": 1}', b'{"other": "x"}', b"\xff"):
            with self.subTest(signature=signature), self.assertRaises(BackupFileError):
                self.backup.preview(self.tampered(lambda files, new=signature: files.update({SIGNATURE: new})))
        self.assertEqual(stored(self.repository), self.before)

    def test_secret_keys(self):
        """A backup signed with a key that was the secret key before is restored, one signed with another key not."""
        with override_settings(SECRET_KEY="new-key", SECRET_KEY_FALLBACKS=[settings.SECRET_KEY]):
            self.assertTrue(self.backup.preview(self.body)["token"])
            _, new = self.backup.export()
            self.assertTrue(self.backup.preview(new)["token"])
        with override_settings(SECRET_KEY="new-key"), self.assertRaises(BackupFileError) as raised:
            self.backup.preview(self.body)
        self.assertIn("another installation", str(raised.exception))
        with self.assertRaises(BackupFileError):
            self.backup.preview(new)

    def test_documents(self):
        """Documents without an id, or with the id of another one, are refused."""

        def twice(data):
            data["collections"]["Sensor"].append(data["collections"]["Sensor"][0])

        for edit in (twice, lambda data: data["collections"]["Sensor"].append({"label": "no id"})):
            with self.assertRaises(BackupFileError):
                self.backup.preview(self.edited(edit))

    def test_other_schema(self):
        """A backup of another schema than the one of the database is refused, and the error names both."""
        self.repository.database[MIGRATIONS_LOG].insert_one({"name": "2026-02-01T000000Z_new", "is_current": True})
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(self.body)
        self.assertIn("2026-02-01T000000Z_new", str(raised.exception))
        self.assertIn("initial", str(raised.exception))
        body = self.edited(lambda data: data.update(schema_migration="2026-02-01T000000Z_new"))
        self.assertTrue(self.backup.preview(body)["token"])
        self.repository.database[MIGRATIONS_LOG].delete_many({})
        with self.assertRaises(BackupFileError) as raised:
            self.backup.preview(body)
        self.assertIn("2026-02-01T000000Z_new", str(raised.exception))

    def errors(self, edit):
        """The errors of the preview of the edited backup by label, which has no token."""
        preview = self.backup.preview(self.edited(edit))
        self.assertIsNone(preview["token"])
        return {error["label"]: error for error in preview["errors"]}

    def test_invalid_documents(self):
        """Every document is validated with the model of its collection, like in the editor."""

        def edit(data):
            hosts, sensors = data["collections"]["SensorHost"], data["collections"]["Sensor"]
            hosts[0]["port"] = 70000
            hosts[1].pop("hostname")
            sensors[0]["type"] = "abacus"

        errors = self.errors(edit)
        self.assertEqual(set(errors), {"Host", "Other", "DMM"})
        self.assertEqual((errors["Host"]["section"], errors["Host"]["id"]), ("Sensor hosts", self.host["id"]))
        self.assertTrue(errors["Host"]["messages"][0].startswith("port: "))
        self.assertTrue(errors["Other"]["messages"][0].endswith("needs the fields: hostname."))
        self.assertIn("abacus", errors["DMM"]["messages"][0])

    def test_unique_indexes(self):
        """Documents of the backup that share the value of a unique index are errors, if the index is about both."""

        def same_address(data):
            data["collections"]["SensorHost"][1]["hostname"] = "192.0.2.1"

        self.assertEqual(set(self.errors(same_address)), {"Other"})

        def disabled(data):
            same_address(data)
            data["collections"]["SensorHost"][1]["enabled"] = False

        self.assertTrue(self.backup.preview(self.edited(disabled))["token"])

        def same_topic(data):
            sensors = data["collections"]["Sensor"]
            sensors[2]["channels"][0]["topic"] = sensors[1]["channels"][0]["topic"]

        errors = self.errors(same_topic)
        self.assertEqual(set(errors), {"LabNode"})
        self.assertIn("Bricklet", errors["LabNode"]["messages"][0])

    def test_unique_index_of_unknown_types(self):
        """The topics are unique among the sensors of all types, also of those the web interface does not know."""

        def edit(data):
            sensors = data["collections"]["Sensor"]
            for sensor in sensors[1:]:
                sensor.update(type="abacus", label="", channels=[{"sid": 0, "topic": "sensors/same"}])

        errors = self.errors(edit)
        self.assertEqual(set(errors), {""})
        self.assertEqual(errors[""]["id"], self.labnode["id"])
        self.assertEqual(len(errors[""]["messages"]), 2)
        self.assertIn(self.bricklet["id"], errors[""]["messages"][1])

    def test_database_error(self):
        """An error of the database is classified."""
        with mock.patch.object(self.backup, "_read", side_effect=pymongo.errors.ServerSelectionTimeoutError("down")):
            with self.assertRaises(DatabaseUnavailable):
                self.backup.preview(self.body)
            with self.assertRaises(DatabaseUnavailable):
                self.backup.restore(self.body, "token")


class EnabledRowsTests(BackupTestCase):
    """The sensors a restore removes whose rows in the sensor data database stay enabled."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.enabled = set()
        self.backup.enabled_rows = self.rows
        # Created after the backup: a restore removes them
        self.first = self.repository.create("tinkerforge-sensors", tinkerforge_data(uid=1, label="First", channels=[]))
        self.second = self.repository.create("labnode-sensors", labnode_data(uid=2, label="Second", channels=[]))
        self.repository.create("hosts", host_data(port=5, label="New host"))

    def rows(self, uuids):
        """The sensors with enabled rows, of those asked for."""
        self.asked.append({str(uuid) for uuid in uuids})
        return {uuid for uuid in uuids if str(uuid) in self.enabled}

    def note(self):
        """The note of the preview."""
        return self.backup.preview(self.body)["enabled_rows"]

    def test_enabled_rows(self):
        """The removed sensors with enabled rows are named; hosts and sensors that stay are not asked for."""
        self.enabled = {self.second["id"], self.generic["id"]}
        self.assertEqual(self.note(), {"sensors": [{"id": self.second["id"], "label": "Second"}], "reason": None})
        self.assertEqual(self.asked, [{self.first["id"], self.second["id"]}])

    def test_nothing_removed(self):
        """Without removed sensors the sensor data database is not asked."""
        self.repository.database["Sensor"].delete_many({"label": {"$in": ["First", "Second"]}})
        self.repository.database["Sensor"].insert_one({"_id": "text", "type": "tinkerforge"})
        self.repository.database["Sensor"].insert_one({"_id": Binary.from_uuid(uuid4()), "type": "abacus"})
        self.assertEqual(self.note(), {"sensors": [], "reason": None})
        self.assertEqual(self.asked, [])

    def test_unavailable(self):
        """If the sensor data database cannot be asked, the preview says why; without one there is nothing to say."""
        self.backup.enabled_rows = mock.Mock(side_effect=DataDatabaseError("connection refused"))
        self.assertEqual(self.note(), {"sensors": [], "reason": "connection refused"})
        self.assertTrue(self.backup.preview(self.body)["token"])
        self.backup.enabled_rows = mock.Mock(side_effect=DataDatabaseNotConfigured())
        self.assertEqual(self.note(), {"sensors": [], "reason": None})
        self.backup.enabled_rows = None
        self.assertEqual(self.note(), {"sensors": [], "reason": None})

    def test_stale_restore(self):
        """The preview raised by a restore that is not confirmed carries the note as well."""
        self.enabled = {self.first["id"]}
        with self.assertRaises(StaleRestore) as raised:
            self.backup.restore(self.body, "other")
        self.assertEqual([sensor["label"] for sensor in raised.exception.preview["enabled_rows"]["sensors"]], ["First"])


class RestoreTests(BackupTestCase):
    """Replacing the documents of the database."""

    def assert_restored(self):
        """The database holds exactly the documents of the backup."""
        now = stored(self.repository)
        for name, documents in self.before.items():
            self.assertCountEqual(now[name], documents)

    def test_round_trip(self):
        """After a restore the database is as when the backup was made, and the changes are counted."""
        new = self.repository.create("hosts", host_data(port=5))
        self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
        self.repository.delete("tinkerforge-sensors", self.bricklet["id"])
        self.repository.delete("labnode-sensors", self.labnode["id"])
        counts = self.restore()
        self.assertEqual(counts["Sensor hosts"], {"added": 0, "changed": 1, "removed": 1})
        self.assertEqual(counts["Sensors"], {"added": 2, "changed": 0, "removed": 0})
        self.assert_restored()
        self.assertEqual(self.sections()["Sensor hosts"]["unchanged"], 2)
        # The restored documents are those of the editor again
        self.assertEqual(self.repository.get("hosts", self.other["id"])["label"], "Other")
        with self.assertRaises(DocumentNotFound):
            self.repository.get("hosts", new["id"])

    def test_empty_database(self):
        """A backup is restored to an empty database."""
        for name in self.before:
            self.repository.database[name].delete_many({})
        self.assertEqual(self.restore()["Sensors"], {"added": 3, "changed": 0, "removed": 0})
        self.assert_restored()

    def test_foreign_fields_and_types(self):
        """Fields the models do not know and the types of the numbers come back as they were."""
        collection = self.repository.database["Sensor"]
        collection.update_one({"label": "DMM"}, {"$set": {"other_program": {"count": Int64(7)}, "ratio": 2.0}})
        _, body = self.backup.export()
        expected = collection.find_one({"label": "DMM"})
        collection.update_one({"label": "DMM"}, {"$unset": {"other_program": 1}, "$set": {"ratio": 3}})
        self.restore(body)
        restored = collection.find_one({"label": "DMM"})
        self.assertEqual(restored, expected)
        self.assertIsInstance(restored["other_program"]["count"], Int64)
        self.assertIsInstance(restored["ratio"], float)

    def test_swapped_unique_values(self):
        """Documents that exchanged the values of a unique index since the backup get them back."""
        hosts = self.repository.database["SensorHost"]
        hosts.create_index([("hostname", 1), ("port", 1)], unique=True)
        hosts.update_one({"label": "Host"}, {"$set": {"hostname": "192.0.2.9"}})
        hosts.update_one({"label": "Other"}, {"$set": {"hostname": "192.0.2.1"}})
        hosts.update_one({"label": "Host"}, {"$set": {"hostname": "192.0.2.2"}})
        self.assertEqual(self.restore()["Sensor hosts"], {"added": 0, "changed": 2, "removed": 0})
        self.assert_restored()

    def test_stale_token(self):
        """Without the token of the preview as it is now, nothing is restored and the new preview is raised."""
        token = self.backup.preview(self.body)["token"]
        self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
        now = stored(self.repository)
        for given in (token, "", "nonsense"):
            with self.subTest(token=given), self.assertRaises(StaleRestore) as raised:
                self.backup.restore(self.body, given)
            self.assertEqual(raised.exception.preview, self.backup.preview(self.body))
        self.assertEqual(stored(self.repository), now)

    def test_backup_with_errors(self):
        """A backup with errors is not restored, whatever the token."""
        body = self.edited(lambda data: data["collections"]["SensorHost"][0].pop("hostname"))
        with self.assertRaises(StaleRestore) as raised:
            self.backup.restore(body, "None")
        self.assertEqual(len(raised.exception.preview["errors"]), 1)
        self.assertEqual(stored(self.repository), self.before)

    def test_changed_during_restore(self):
        """A change between the preview and the transaction stops the restore: the new preview is raised."""
        self.repository.delete("tinkerforge-sensors", self.bricklet["id"])
        token = self.backup.preview(self.body)["token"]

        def transaction(_, callback):
            self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
            return callback(None)

        self.backup.transaction = transaction
        with self.assertRaises(StaleRestore) as raised:
            self.backup.restore(self.body, token, USER)
        self.assertEqual(len(raised.exception.preview["sections"][0]["changed"]), 1)
        self.assertEqual(self.repository.list("tinkerforge-sensors"), [])
        # Nobody restored the sensor: a later change is not the user's
        revision = compute_revision(self.before["Sensor"][1])
        self.assertIsNone(lookup_writer("tinkerforge-sensors", self.bricklet["id"], revision))

    def test_writers(self):
        """The user is remembered as the writer of the restored documents and of the deletions."""
        new = self.repository.create("hosts", host_data(port=5), user="other")
        self.repository.update("hosts", self.other["id"], {"label": "Renamed"}, partial=True)
        self.repository.delete("tinkerforge-sensors", self.bricklet["id"])
        unknown = {"_id": Binary.from_uuid(uuid4()), "type": "abacus"}
        self.repository.database["Sensor"].insert_one(unknown)
        self.restore()
        other = next(raw for raw in self.before["SensorHost"] if raw["label"] == "Other")
        self.assertEqual(lookup_writer("hosts", self.other["id"], compute_revision(other)), USER)
        bricklet = next(raw for raw in self.before["Sensor"] if raw["label"] == "Bricklet")
        self.assertEqual(lookup_writer("tinkerforge-sensors", self.bricklet["id"], compute_revision(bricklet)), USER)
        self.assertEqual(lookup_writer("hosts", new["id"], None), USER)
        self.assert_restored()

    def test_failed_transaction(self):
        """If the database refuses the transaction, the error is classified and the writers are forgotten again."""
        new = self.repository.create("hosts", host_data(port=5))
        self.repository.delete("hosts", new["id"], user="other")
        again = self.repository.database["SensorHost"]
        again.insert_one({"_id": Binary.from_uuid(uuid4()), "hostname": "192.0.2.7", "port": 1, "label": "Extra"})
        token = self.backup.preview(self.body)["token"]
        error = pymongo.errors.OperationFailure("Transaction numbers are only allowed on a replica set member", 20)
        self.backup.transaction = mock.Mock(side_effect=error)
        with self.assertRaises(DatabaseRefused) as raised:
            self.backup.restore(self.body, token, USER)
        self.assertIn("replica set", str(raised.exception))
        self.assertEqual(lookup_writer("hosts", new["id"], None), "other")
