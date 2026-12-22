"""Tests of the backup API: permissions, the files, the preview and the restore of both databases."""

import gzip
import io
import json
import re
import tarfile
from unittest import mock
from uuid import uuid4

import pymongo.errors
from django.test import Client, override_settings
from django.urls import reverse

from configdb.backup import ConfigBackup
from configdb.data_backup import SensorsBackup
from configdb.repository import DatabaseUnavailable
from configdb.tests.fixtures import host_data, make_repository, tinkerforge_data
from configdb.tests.test_backup import content
from service import backup_views
from service.tests.base import ApiTestCase
from service.tests.fake_postgres import FakeServer

CONFIG_URL = reverse("service:backup-config")
SENSORS_URL = reverse("service:backup-sensors")
RESTORE_CONFIG_URL = reverse("service:restore-config")
RESTORE_SENSORS_URL = reverse("service:restore-sensors")


class BackupApiTestCase(ApiTestCase):
    """An admin, a configuration database with a host and a sensor, and the table with the row of its channel."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.repository = make_repository()
        self.host = self.repository.create("hosts", host_data())
        self.repository.create("tinkerforge-sensors", tinkerforge_data())
        self.config = ConfigBackup(self.repository.client, "sensor_config", lambda client, callback: callback(None))
        self.server = FakeServer()
        self.server.add("Temperature", True, 0, None)
        for name, value in (("config_backup", lambda: self.config), ("SensorsBackup", self.sensors_backup)):
            patcher = mock.patch.object(backup_views, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sensors_backup(self):
        """The backup of the fake table."""
        return SensorsBackup(self.server.connect)

    def post(self, url, body, token=None):
        """Send a backup file, with the token to confirm its restore."""
        return self.send("post", url if token is None else f"{url}?confirm={token}", body)


class PermissionTests(BackupApiTestCase):
    """Every endpoint is restricted to admins."""

    def test_matrix(self):
        """Anonymous users get 401, viewers and editors 403, and nothing is restored."""
        body = self.client.get(CONFIG_URL).content
        self.repository.delete("hosts", self.host["id"])
        token = self.post(RESTORE_CONFIG_URL, body).json()["token"]
        for user, expected in ((None, 401), (self.viewer, 403), (self.editor, 403)):
            self.client.logout()
            if user is not None:
                self.client.force_login(user)
            for url in (CONFIG_URL, SENSORS_URL):
                self.assertEqual(self.client.get(url).status_code, expected, (user, url))
            for url in (RESTORE_CONFIG_URL, RESTORE_SENSORS_URL):
                self.assertEqual(self.post(url, body, token).status_code, expected, (user, url))
        self.assertEqual(self.repository.list("hosts"), [])

    def test_methods(self):
        """A backup is read with GET and restored with POST."""
        for url in (CONFIG_URL, SENSORS_URL):
            self.assertEqual(self.client.post(url).status_code, 405)
        for url in (RESTORE_CONFIG_URL, RESTORE_SENSORS_URL):
            self.assertEqual(self.client.get(url).status_code, 405)

    def test_csrf(self):
        """A restore needs the CSRF token."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        for url in (RESTORE_CONFIG_URL, RESTORE_SENSORS_URL):
            self.assertEqual(self.send("post", url, "{}", client=client).status_code, 403)

    def test_repository(self):
        """The configuration is backed up from the database of the effective settings."""
        mock.patch.stopall()
        sensor = uuid4()
        self.server.rows[0].uuid = sensor
        with (
            mock.patch.object(backup_views, "get_repository", return_value=self.repository),
            mock.patch.object(backup_views, "SensorsBackup", self.sensors_backup),
        ):
            backup = backup_views.config_backup()
        self.assertIs(backup.client, self.repository.client)
        self.assertEqual(backup.database_name, "sensor_config")
        # It asks the sensor data database for the rows of the sensors a restore removes
        assert backup.enabled_rows is not None
        self.assertEqual(backup.enabled_rows([sensor, uuid4()]), {sensor})

    @override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=100, RESTORE_MAX_SIZE=20000)
    def test_file_size(self):
        """A backup file may be larger than other requests, up to its own limit."""
        body = self.client.get(CONFIG_URL).content
        self.assertGreater(len(body), 100)
        self.assertEqual(self.post(RESTORE_CONFIG_URL, body).status_code, 200)
        # A file that is small until it is decompressed counts with its decompressed size
        bomb = gzip.compress(b" " * 10**6)
        self.assertLess(len(bomb), 20000)
        for url in (RESTORE_CONFIG_URL, RESTORE_SENSORS_URL):
            for too_large in (body + bytes(20000), bomb):
                response = self.post(url, too_large)
                self.assertEqual(response.status_code, 413)
                self.assertTrue(response.json()["error"])

    def test_file_formats(self):
        """A backup is restored compressed, as downloaded, or decompressed, with the same token for both."""
        compressed = self.client.get(CONFIG_URL).content
        plain = gzip.decompress(compressed)
        self.repository.delete("hosts", self.host["id"])
        token = self.post(RESTORE_CONFIG_URL, compressed).json()["token"]
        self.assertEqual(self.post(RESTORE_CONFIG_URL, plain).json()["token"], token)
        self.assertEqual(self.post(RESTORE_CONFIG_URL, plain, token).status_code, 200)
        self.assertEqual(len(self.repository.list("hosts")), 1)
        rows = gzip.decompress(self.client.get(SENSORS_URL).content)
        self.assertEqual(self.post(RESTORE_SENSORS_URL, rows).status_code, 200)

    def test_damaged_file(self):
        """A compressed file that is damaged or cut off is no backup: 422."""
        compressed = self.client.get(CONFIG_URL).content
        damaged = compressed[:20] + bytes(20) + compressed[40:]
        for url in (RESTORE_CONFIG_URL, RESTORE_SENSORS_URL):
            for body in (damaged, compressed[:-12]):
                response = self.post(url, body)
                self.assertEqual(response.status_code, 422)
                self.assertTrue(response.json()["error"])


class ConfigBackupTests(BackupApiTestCase):
    """The backup of the configuration database."""

    def test_download(self):
        """The backup is a compressed archive to save, named after the time it was made."""
        response = self.client.get(CONFIG_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/gzip")
        with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
            names = archive.getnames()
            created = json.loads(content(archive, "kraken-backup.json"))["created"]
        self.assertIn("sensor_config/SensorHost.bson", names)
        self.assertIn("sensor_config/Sensor.metadata.json", names)
        (name,) = re.findall(
            r'^attachment; filename="(kraken-config-\d{8}T\d{6}Z\.tar\.gz)"$', response["Content-Disposition"]
        )
        self.assertEqual(name.replace("kraken-config-", "")[:8], created[:10].replace("-", ""))

    def test_invalid_database(self):
        """No backup is made of a database with an invalid document: 422 names the document."""
        self.repository.database["SensorHost"].update_one({}, {"$set": {"port": 70000}})
        response = self.client.get(CONFIG_URL)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("Content-Disposition", response)
        [error] = response.json()["details"]
        self.assertEqual((error["section"], error["id"], error["label"]), ("Sensor hosts", self.host["id"], "Host"))
        self.assertTrue(error["messages"])

    def test_preview_and_restore(self):
        """The file alone is previewed and changes nothing; with the token of the preview it is restored and logged."""
        body = self.client.get(CONFIG_URL).content
        self.repository.delete("hosts", self.host["id"])
        preview = self.post(RESTORE_CONFIG_URL, body)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual([item["id"] for item in preview.json()["sections"][0]["added"]], [self.host["id"]])
        self.assertEqual(self.repository.list("hosts"), [])
        with self.assertLogs("service.backup_views", "INFO") as logs:
            response = self.post(RESTORE_CONFIG_URL, body, preview.json()["token"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["restored"]["Sensor hosts"], {"added": 1, "changed": 0, "removed": 0})
        self.assertEqual([host["id"] for host in self.repository.list("hosts")], [self.host["id"]])
        [record] = logs.records
        self.assertIn(self.admin.username, record.getMessage())
        self.assertIn("Sensor hosts: 1 added, 0 changed, 0 removed", record.getMessage())

    def test_stale(self):
        """A restore confirmed for another state of the database answers 409 with the preview as it is now."""
        body = self.client.get(CONFIG_URL).content
        token = self.post(RESTORE_CONFIG_URL, body).json()["token"]
        self.repository.delete("hosts", self.host["id"])
        response = self.post(RESTORE_CONFIG_URL, body, token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["details"], self.post(RESTORE_CONFIG_URL, body).json())
        self.assertEqual(self.repository.list("hosts"), [])

    def test_not_a_backup(self):
        """A file that is no backup of the configuration answers 422 and says why."""
        for body in ("{", "[]", self.client.get(SENSORS_URL).content):
            response = self.post(RESTORE_CONFIG_URL, body)
            self.assertEqual(response.status_code, 422)
            self.assertTrue(response.json()["error"])

    def test_database_errors(self):
        """503 if the database is unavailable, 502 with its reason if it refuses."""
        with mock.patch.object(backup_views, "config_backup", side_effect=DatabaseUnavailable("down")):
            with self.assertLogs("configdb.views", "WARNING"):
                self.assertEqual(self.client.get(CONFIG_URL).status_code, 503)
        refused = pymongo.errors.OperationFailure("not authorized", 13)
        self.config.transaction = mock.Mock(side_effect=refused)
        with self.assertLogs("configdb.views", "WARNING"):
            response = self.client.get(CONFIG_URL)
        self.assertEqual(response.status_code, 502)
        self.assertIn("not authorized", response.json()["error"])


class SensorsBackupTests(BackupApiTestCase):
    """The backup of the table sensors."""

    def test_download(self):
        """The backup is a compressed script to save, named after the time it was made."""
        response = self.client.get(SENSORS_URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/gzip")
        self.assertIn(b"\n1\tTemperature\tt\t0\t\\N\n\\.\n", gzip.decompress(response.content))
        self.assertRegex(
            response["Content-Disposition"], r'^attachment; filename="kraken-sensors-\d{8}T\d{6}Z\.sql\.gz"$'
        )

    def test_preview_and_restore(self):
        """The file alone is previewed and changes nothing; with the token of the preview it is restored and logged."""
        body = self.client.get(SENSORS_URL).content
        self.server.rows[0].label = "Renamed"
        preview = self.post(RESTORE_SENSORS_URL, body)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual([item["id"] for item in preview.json()["sections"][0]["changed"]], ["1"])
        self.assertEqual(self.server.rows[0].label, "Renamed")
        with self.assertLogs("service.backup_views", "INFO") as logs:
            response = self.post(RESTORE_SENSORS_URL, body, preview.json()["token"])
        self.assertEqual(
            response.json(), {"restored": {"Rows": {"added": 0, "changed": 1, "removed": 0, "measurements": 0}}}
        )
        self.assertEqual(self.server.rows[0].label, "Temperature")
        [record] = logs.records
        self.assertIn(self.admin.username, record.getMessage())
        self.assertIn("0 added, 1 changed", record.getMessage())

    def test_stale(self):
        """A restore confirmed for another state of the table answers 409 with the preview as it is now."""
        body = self.client.get(SENSORS_URL).content
        token = self.post(RESTORE_SENSORS_URL, body).json()["token"]
        self.server.rows[0].label = "Renamed"
        response = self.post(RESTORE_SENSORS_URL, body, token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["details"], self.post(RESTORE_SENSORS_URL, body).json())
        self.assertEqual(self.server.rows[0].label, "Renamed")

    def test_not_a_backup(self):
        """A file that is no backup of the table answers 422."""
        self.assertEqual(self.post(RESTORE_SENSORS_URL, self.client.get(CONFIG_URL).content).status_code, 422)

    def test_database_down(self):
        """503 with the reason if the database is unavailable."""
        self.server.down = True
        with self.assertLogs("service.backup_views", "WARNING"):
            response = self.client.get(SENSORS_URL)
        self.assertEqual(response.status_code, 503)
        self.assertIn("connection refused", response.json()["details"])
