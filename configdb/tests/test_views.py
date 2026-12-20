"""Tests of the JSON API of the configuration database."""

import gzip
import json
from unittest import mock
from uuid import uuid4

import pymongo.errors
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from configdb.changes import lookup_writer, reset_change_hub
from configdb.datadb import DataDatabase
from configdb.repository import DatabaseUnavailable, reset_repository
from configdb.schema import COLLECTIONS
from service.tests.fake_postgres import FakeServer
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, isolate_settings

from .fixtures import generic_data, host_data, labnode_data, make_repository, tinkerforge_data


class ApiTestCase(TestCase):
    """Logs in a staff user and replaces the database by an in-memory one."""

    def setUp(self):
        self.user = get_user_model().objects.create_superuser("admin", password="password")
        self.client.force_login(self.user)
        self.repository = make_repository()
        patcher = mock.patch("configdb.views.get_repository", return_value=self.repository)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(reset_change_hub)

    def send(self, method, url, data=None, raw=None, **headers):
        """Send a JSON request."""
        body = raw if raw is not None else json.dumps(data)
        return getattr(self.client, method)(url, data=body, content_type="application/json", headers=headers)


class AccessTests(ApiTestCase):
    """Authentication and permissions."""

    def test_anonymous(self):
        """Anonymous users get 401."""
        self.client.logout()
        for url in (
            reverse("configdb:schema"),
            reverse("configdb:collection", args=["hosts"]),
            reverse("configdb:document", args=["hosts", uuid4()]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 401)

    def test_non_staff_users_can_only_read(self):
        """Users that are not staff can read, but not write."""
        self.user.is_staff = False
        self.user.save()
        url = reverse("configdb:collection", args=["hosts"])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.send("post", url, host_data())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.repository.list("hosts"), [])

    def test_method_not_allowed(self):
        """Unsupported methods get 405 with the allowed methods."""
        response = self.client.post(reverse("configdb:schema"))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "GET")
        response = self.client.delete(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "GET, POST")
        response = self.client.post(reverse("configdb:document", args=["hosts", uuid4()]))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "GET, PUT, PATCH, DELETE")


class SchemaViewTests(ApiTestCase):
    """The description of the collections."""

    def test_schema(self):
        """All collections are described, including the form descriptors and the JSON schema."""
        response = self.client.get(reverse("configdb:schema"))
        self.assertEqual(response.status_code, 200)
        collections = {item["slug"]: item for item in response.json()["collections"]}
        self.assertEqual(set(collections), {"hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"})
        hosts = collections["hosts"]
        self.assertEqual(hosts["collection"], "SensorHost")
        self.assertEqual(hosts["unique_fields"], ["hostname", "port"])
        self.assertEqual(hosts["unique_among"], "enabled hosts")
        # The sensors of all types share a collection; the form marks the unique field of their type
        self.assertEqual({collections[slug]["collection"] for slug in collections if slug != "hosts"}, {"Sensor"})
        self.assertEqual(collections["tinkerforge-sensors"]["unique_fields"], ["uid"])
        self.assertEqual(collections["generic-sensors"]["unique_fields"], ["host"])
        self.assertEqual(hosts["form"]["widget"], "fieldset")
        self.assertEqual(hosts["json_schema"]["title"], "SensorHostModel")
        # The id of a sensor is described by its name in the API, not as it is stored
        self.assertIn("id", collections["labnode-sensors"]["json_schema"]["properties"])
        self.assertTrue(hosts["label"] and hosts["description"])
        # The channel names and functions of the device types, keyed by the device type as a JSON string
        self.assertIsNone(hosts["device_types"])
        temperature = collections["tinkerforge-sensors"]["device_types"]["2113"]
        self.assertEqual(temperature["channels"], [{"sid": 0, "name": "get_temperature"}])
        self.assertIn("set_heater_configuration", [function["name"] for function in temperature["functions"]])
        self.assertEqual(collections["labnode-sensors"]["device_types"]["0"]["name"], "PID Controller")

    def test_schema_is_compressed(self):
        """The schema, with the functions of all device types, is sent gzip-compressed to clients that accept it."""
        response = self.client.get(reverse("configdb:schema"), headers={"accept-encoding": "gzip"})
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertEqual(json.loads(gzip.decompress(response.content))["collections"][0]["slug"], "hosts")


class CollectionViewTests(ApiTestCase):
    """Listing and creating documents."""

    def test_list(self):
        """All documents are listed."""
        host = self.repository.create("hosts", host_data())
        response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"documents": [host]})

    def test_create(self):
        """New documents are created with 201, their revision as ETag and the user remembered as the writer."""
        response = self.send("post", reverse("configdb:collection", args=["hosts"]), host_data())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.repository.list("hosts"), [response.json()])
        revision = response.json()["_revision"]
        self.assertEqual(response["ETag"], f'"{revision}"')
        self.assertEqual(lookup_writer("hosts", response.json()["id"], revision), str(self.user.pk))
        response = self.send(
            "post", reverse("configdb:collection", args=["generic-sensors"]), generic_data(response.json()["id"])
        )
        self.assertEqual(response.status_code, 201)

    def test_numbers_that_are_not_finite(self):
        """
        An interval of infinity is refused with an error the client can read. The error of the model would quote the
        input as ``Infinity``, which is no JSON.
        """
        url = reverse("configdb:collection", args=["hosts"])
        for number in ("1e999", "Infinity", "NaN"):
            raw = json.dumps(host_data(reconnect_interval="NUMBER")).replace('"NUMBER"', number)
            response = self.send("post", url, raw=raw)
            with self.subTest(number):
                self.assertEqual(response.status_code, 400)
                self.assertIn("NaN, Infinity and numbers too large", response.json()["error"])
        self.assertEqual(self.repository.list("hosts"), [])

    def test_errors(self):
        """Invalid JSON, invalid documents, duplicates and unknown collections."""
        url = reverse("configdb:collection", args=["hosts"])
        response = self.send("post", url, raw="{")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid JSON", response.json()["error"])
        self.assertEqual(self.send("post", url, [1]).status_code, 400)

        response = self.send("post", url, host_data(port=0))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["details"][0]["loc"], ["port"])

        self.assertEqual(self.send("post", url, host_data()).status_code, 201)
        response = self.send("post", url, host_data())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["details"], {"fields": ["hostname", "port"], "among": "enabled hosts"})
        self.assertEqual(response.json()["error"], "Another of the enabled hosts has the same hostname, port.")
        # A disabled host may share the hostname and port, but enabling it fails
        response = self.send("post", url, host_data(enabled=False))
        self.assertEqual(response.status_code, 201)
        detail = reverse("configdb:document", args=["hosts", response.json()["id"]])
        etag = f'"{response.json()["_revision"]}"'
        self.assertEqual(self.send("patch", detail, {"enabled": True}, If_Match=etag).status_code, 409)
        # The uid is unique among the sensors of a type, the topics among the enabled sensors of all types: the
        # response names the field, the documents and where the value is
        url = reverse("configdb:collection", args=["tinkerforge-sensors"])
        self.assertEqual(self.send("post", url, tinkerforge_data()).status_code, 201)
        response = self.send("post", url, tinkerforge_data(channels=[]))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["details"], {"fields": ["uid"], "among": "Tinkerforge sensors", "loc": ["uid"]}
        )
        # The id of a LabNode config is the uuid of its device: a second config of the device is refused
        labnodes = reverse("configdb:collection", args=["labnode-sensors"])
        labnode = self.send("post", labnodes, labnode_data()).json()
        response = self.send("post", labnodes, labnode_data(id=labnode["id"], uid=2, channels=[]))
        self.assertEqual((response.status_code, response.json()["details"]), (409, {"fields": ["id"]}))
        response = self.send("post", url, tinkerforge_data(uid=1))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["details"],
            {"fields": ["channels.topic"], "among": "enabled sensors", "loc": ["channels", 0, "topic"]},
        )
        self.assertIn("sensors/t", response.json()["error"])

        response = self.client.get(reverse("configdb:collection", args=["nope"]))
        self.assertEqual(response.status_code, 404)
        self.assertIn("nope", response.json()["error"])

    def test_database_unavailable(self):
        """Database errors result in 503."""
        self.repository.database = mock.MagicMock()
        self.repository.database.__getitem__.return_value.find.side_effect = pymongo.errors.ServerSelectionTimeoutError(
            "timeout"
        )
        with self.assertLogs("configdb.views", "WARNING") as logs:
            response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "The configuration database is unavailable.", "details": "timeout"})
        self.assertEqual(logs.output, ["WARNING:configdb.views:The configuration database is unavailable: timeout"])

    def test_database_errors_without_reason(self):
        """Only admins get the reason of a 503 or a 502: it names servers and databases. It is logged for all."""
        self.client.force_login(get_user_model().objects.create_user("erin", password="password", is_staff=True))
        collection = self.repository.database = mock.MagicMock()
        find = collection.__getitem__.return_value.find
        find.side_effect = pymongo.errors.ServerSelectionTimeoutError("db.example.com:27017: timeout")
        with self.assertLogs("configdb.views", "WARNING") as logs:
            response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 503)
        unavailable = response.json()
        self.assertEqual(list(unavailable), ["error"])
        self.assertNotIn("db.example.com", unavailable["error"])
        self.assertIn("db.example.com:27017: timeout", logs.output[0])

        find.side_effect = pymongo.errors.OperationFailure("not authorized on sensor_config", 13, {"code": 13})
        with self.assertLogs("configdb.views", "WARNING") as logs:
            response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), unavailable, "the same for every error")
        self.assertIn("sensor_config", logs.output[0])

    def test_database_refused(self):
        """A request the database refuses results in 502 with the reason, e.g. a user who may not write."""
        message = 'not authorized on sensor_config to execute command { insert: "Host" }'
        error = pymongo.errors.OperationFailure(
            message, 13, {"errmsg": message, "code": 13, "codeName": "Unauthorized"}
        )
        self.repository.database = mock.MagicMock()
        self.repository.database.__getitem__.return_value.find_one.return_value = None
        self.repository.database.__getitem__.return_value.insert_one.side_effect = error
        with self.assertLogs("configdb.views", "WARNING") as logs:
            response = self.client.post(
                reverse("configdb:collection", args=["hosts"]), host_data(), content_type="application/json"
            )
        self.assertEqual(response.status_code, 502)
        self.assertIn("(Unauthorized)", logs.output[0])
        self.assertEqual(
            response.json(),
            {
                "error": "The configuration database refused the request (Unauthorized): not authorized on "
                "sensor_config to execute command insert. The database user needs the role readWrite on the database "
                "sensor_config."
            },
        )

    @override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"password": "pw-1"})
    def test_database_unavailable_hides_passwords(self):
        """Passwords in URIs echoed by pymongo are not returned; other text is left alone (no guessing oracle)."""
        isolate_settings(self)
        self.repository.database = mock.MagicMock()
        self.repository.database.__getitem__.return_value.find.side_effect = pymongo.errors.ConfigurationError(
            "mongodb://u:other@db with pw-1"
        )
        response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.json()["details"], "mongodb://u:********@db with pw-1")


class DocumentViewTests(ApiTestCase):
    """Reading, updating and deleting a document."""

    def setUp(self):
        super().setUp()
        self.host = self.repository.create("hosts", host_data())
        self.url = reverse("configdb:document", args=["hosts", self.host["id"]])
        self.etag = f'"{self.host["_revision"]}"'

    def test_get(self):
        """A single document is returned with its revision as ETag."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.host)
        self.assertEqual(response["ETag"], f'"{self.host["_revision"]}"')

    def test_put_and_patch(self):
        """PUT replaces the document, PATCH changes single fields. Both need the current revision."""
        response = self.send("put", self.url, host_data(port=1, description="Lab"), If_Match=self.etag)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["port"], response.json()["description"]), (1, "Lab"))
        self.assertEqual(response["ETag"], f'"{response.json()["_revision"]}"')
        self.assertEqual(lookup_writer("hosts", self.host["id"], response.json()["_revision"]), str(self.user.pk))
        revision = response.json()["_revision"]  # Unquoted is accepted too
        response = self.send("patch", self.url, {"enabled": False, "_revision": "ignored"}, If_Match=revision)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["port"], response.json()["enabled"]), (1, False))
        etag = response["ETag"]
        # A weak entity tag, e.g. from a proxy that compressed the response, counts like the strong one
        response = self.send("patch", self.url, {"description": "Weak"}, If_Match=f"W/{etag}")
        self.assertEqual((response.status_code, response.json()["description"]), (200, "Weak"))
        etag = response["ETag"]
        response = self.send("patch", self.url, {"port": "x"}, If_Match=etag)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.send("put", self.url, raw="null", If_Match=etag).status_code, 400)

    def test_delete(self):
        """Deleted documents are gone."""
        response = self.client.delete(self.url, headers={"If-Match": self.etag})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.delete(self.url, headers={"If-Match": self.etag}).status_code, 404)
        self.assertEqual(lookup_writer("hosts", self.host["id"], None), str(self.user.pk))

    def test_if_match_required(self):
        """Changes without the revision are refused with 428, before anything else is checked."""
        for method in ("put", "patch", "delete"):
            for headers in ({}, {"If_Match": " "}):
                with self.subTest(method=method, headers=headers):
                    response = self.send(method, self.url, raw="{", **headers)
                    self.assertEqual(response.status_code, 428)
                    self.assertEqual(
                        response.json(), {"error": "If-Match header with the document revision is required."}
                    )
        self.assertEqual(self.repository.get("hosts", self.host["id"]), self.host)

    def test_stale_revision(self):
        """A change based on an old revision is refused with 412, the current document and who changed it."""
        alice = get_user_model().objects.create_user("alice")
        current = self.repository.update(
            "hosts", self.host["id"], {"label": "theirs"}, partial=True, user=str(alice.pk)
        )
        for method in ("put", "patch", "delete"):
            with self.subTest(method=method):
                response = self.send(method, self.url, host_data(label="mine"), If_Match=self.etag)
                self.assertEqual(response.status_code, 412)
                self.assertEqual(
                    response.json(),
                    {
                        "error": "The document was changed by someone else.",
                        "details": {"document": current, "changed_by": "alice"},
                    },
                )
        # The current username: a user renamed since is shown with the new name, a user deleted since as such
        alice.username = "alicia"
        alice.save()
        response = self.send("patch", self.url, {}, If_Match=self.etag)
        self.assertEqual(response.json()["details"]["changed_by"], "alicia")
        alice.delete()
        response = self.send("patch", self.url, {}, If_Match=self.etag)
        self.assertEqual(response.json()["details"]["changed_by"], "a deleted user")
        self.repository.database[COLLECTIONS["hosts"].collection].update_one({}, {"$set": {"label": "mongosh"}})
        response = self.send("patch", self.url, {}, If_Match=current["_revision"])
        self.assertEqual(response.status_code, 412)
        self.assertIsNone(response.json()["details"]["changed_by"])
        self.assertEqual(response.json()["details"]["document"]["label"], "mongosh")

    def test_data_db_reason_for_admins_only(self):
        """Why the sensor data database is unavailable is the error of the driver: only admins get it."""
        unavailable = {"available": False, "configured": True, "reason": "pg.example.com:5432: connection refused"}
        sensor = self.repository.create("tinkerforge-sensors", tinkerforge_data())
        url = reverse("configdb:document", args=["tinkerforge-sensors", sensor["id"]])
        with mock.patch.object(self.repository, "get", return_value=sensor | {"_data_db": unavailable}):
            self.assertEqual(self.client.get(url).json()["_data_db"], unavailable)
            self.client.force_login(get_user_model().objects.create_user("erin", password="password", is_staff=True))
            data_db = self.client.get(url).json()["_data_db"]
            self.assertIsNone(data_db["reason"])
            self.assertTrue(data_db["message"])
            self.assertNotIn("pg.example.com", data_db["message"])
        # Without a sensor data database, nothing fails
        unconfigured = {"available": False, "configured": False, "reason": None}
        with mock.patch.object(self.repository, "get", return_value=sensor | {"_data_db": unconfigured}):
            self.assertIsNone(self.client.get(url).json()["_data_db"]["message"])

    def test_not_found(self):
        """A missing document is reported as 404, even with a revision."""
        url = reverse("configdb:document", args=["hosts", uuid4()])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.send("patch", url, {}, If_Match=self.etag).status_code, 404)
        self.assertEqual(self.client.delete(url, headers={"If-Match": self.etag}).status_code, 404)


class StoredDataViewTests(ApiTestCase):
    """GET stored-data/."""

    def setUp(self):
        super().setUp()
        self.url = reverse("configdb:stored_data")
        self.server = FakeServer()
        self.repository.data_database = DataDatabase(self.server.connect)
        self.with_data, self.without = uuid4(), uuid4()
        self.server.add("T", False, 0, self.with_data)
        self.server.data.add(self.server.add("T", True, 1, self.with_data).id)
        self.server.add("U", True, 0, self.without)

    def ask(self, *ids):
        """Ask for the sensors `ids`."""
        return self.send("post", self.url, {"ids": [str(value) for value in ids]})

    def test_stored(self):
        """One answer per sensor, in one query; a sensor without rows has no data."""
        unknown = uuid4()
        response = self.ask(self.with_data, self.without, unknown)
        self.assertEqual(response.status_code, 200)
        stored = {str(self.with_data): True, str(self.without): False, str(unknown): False}
        self.assertEqual(response.json(), {"stored": stored})
        self.assertEqual(len(self.server.statements), 1)

    def test_no_ids(self):
        """Nothing is asked without ids."""
        self.assertEqual(self.ask().json(), {"stored": {}})
        self.assertEqual(self.server.statements, [])

    def test_unknown(self):
        """Not known if the data may not be read or the database is unavailable; admins are told why."""
        self.server.reads_data = False
        self.assertEqual(
            self.ask(self.with_data).json(),
            {"stored": None, "reason": "InsufficientPrivilege: permission denied for table sensor_data"},
        )
        self.server.down = True
        self.assertEqual(self.ask(self.with_data).json(), {"stored": None, "reason": "connection refused"})
        self.client.force_login(get_user_model().objects.create_user("erin", password="password", is_staff=True))
        self.assertEqual(self.ask(self.with_data).json(), {"stored": None, "reason": None})

    def test_reports_data_read(self):
        """A refused lookup tells the monitor that sensor_data cannot be read, an answered one that it can."""
        with mock.patch("service.datapool.report_data_read") as report:
            self.server.reads_data = False
            self.ask(self.with_data)
            self.server.reads_data = True
            self.ask(self.with_data)
            self.assertEqual(report.call_args_list, [mock.call(False), mock.call(True)])
            # Nothing was read, or it failed for another reason: nothing is known
            report.reset_mock()
            self.ask()
            self.server.down = True
            self.ask(self.with_data)
            report.assert_not_called()

    def test_config_database_unavailable(self):
        """Without the repository, the answer is the error of the configuration database."""
        with mock.patch("configdb.views.get_repository", side_effect=DatabaseUnavailable("down")):
            self.assertEqual(self.ask(self.with_data).status_code, 503)

    def test_errors(self):
        """The body must be an object with a list of uuids; only POST; for editors and admins only."""
        for body in ({}, {"ids": "x"}, {"ids": ["x"]}, {"ids": [5]}, {"ids": [None]}):
            with self.subTest(body=body):
                response = self.send("post", self.url, body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": '"ids" must be a list of uuids.'})
        self.assertEqual(self.send("post", self.url, raw="[").status_code, 400)
        response = self.client.get(self.url)
        self.assertEqual((response.status_code, response["Allow"]), (405, "POST"))
        self.user.is_staff = False
        self.user.save()
        self.assertEqual(self.ask(self.with_data).status_code, 403)
        self.client.logout()
        self.assertEqual(self.ask(self.with_data).status_code, 401)

    def test_csrf(self):
        """The CSRF token is required, like for the other writes."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.url, data="{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)


class InvalidHostTests(TestCase):
    """The API with a host of the configuration database that the driver refuses: no client can be created."""

    def test_unavailable(self):
        """The requests are answered with 503 and the reason, like those to a database that is down."""
        isolate_settings(self)
        self.addCleanup(reset_repository)
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="password"))
        for host, reason in (
            ("mongodb://db.example.com/?replicaSet", "MongoDB URI options are key=value pairs"),
            ("mongodb://u:s%40cret@db.example.com:99999", "Port must be an integer between 0 and 65535"),
        ):
            reset_repository()
            with (
                self.subTest(host=host),
                override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"host": host}),
            ):
                for method, url in (
                    ("get", reverse("configdb:collection", args=["hosts"])),
                    ("post", reverse("configdb:collection", args=["hosts"])),
                    ("get", reverse("configdb:document", args=["hosts", uuid4()])),
                ):
                    with self.assertLogs("configdb", "WARNING"):
                        response = getattr(self.client, method)(url, content_type="application/json")
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(
                        response.json(), {"error": "The configuration database is unavailable.", "details": reason}
                    )


class DuplicateLabelTests(ApiTestCase):
    """A database label is unique among the channels that store their data."""

    def test_refused(self):
        """A sensor with the label of another channel that stores its data is not saved: 422 at the label."""
        url = reverse("configdb:collection", args=["tinkerforge-sensors"])
        channel = {"interval": 1, "topic": "sensors/t", "unit": "K", "database": {"enabled": True, "label": "T"}}
        first = tinkerforge_data(channels=[channel | {"sid": 1}])
        self.assertEqual(self.send("post", url, first).status_code, 201)
        second = [
            {"sid": 2, "interval": 1, "topic": "sensors/h", "unit": "%"},
            channel | {"sid": 0, "topic": "sensors/p"},
        ]
        response = self.send("post", url, tinkerforge_data(uid=2, channels=second))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["details"],
            [
                {
                    "type": "duplicate_label",
                    "loc": ["channels", 1, "database", "label"],
                    "msg": 'The database label is already used by channel 1 of the Tinkerforge sensor "Bricklet".',
                    "input": "T",
                }
            ],
        )
        self.assertEqual(len(self.client.get(url).json()["documents"]), 1)
