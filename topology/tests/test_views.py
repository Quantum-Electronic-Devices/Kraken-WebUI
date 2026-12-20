"""Tests of the topology JSON API."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from configdb.repository import DatabaseRefused, DatabaseUnavailable, get_repository, reset_repository
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, isolate_settings

HOST_ID = "aaaaaaaa-0000-0000-0000-000000000001"
SENSOR_ID = "bbbbbbbb-0000-0000-0000-000000000001"


class FakeRepository:
    """A repository serving fixed documents."""

    def __init__(self, documents):
        self.documents = documents
        self.calls = []

    def list(self, collection):
        """Return the documents of a collection."""
        self.calls.append(collection)
        return self.documents.get(collection, [])


class GraphViewTests(TestCase):
    """GET /api/topology/graph/"""

    url = reverse("topology:graph")

    def setUp(self):
        self.user = get_user_model().objects.create_user("alice", password="secret")
        self.admin = get_user_model().objects.create_superuser("carol", password="secret")
        self.repository = FakeRepository(
            {
                "hosts": [{"id": HOST_ID, "label": "GPIB", "enabled": True, "driver": "linux_gpib", "node_id": None}],
                "generic-sensors": [
                    {
                        "id": SENSOR_ID,
                        "label": "DMM",
                        "enabled": True,
                        "host": HOST_ID,
                        "channels": [{"sid": 0, "topic": "sensors/dmm"}],
                    }
                ],
            }
        )
        patcher = mock.patch("topology.views.get_repository", return_value=self.repository)
        self.get_repository = patcher.start()
        self.addCleanup(patcher.stop)

    def test_anonymous(self):
        """Anonymous users get a 401."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "Authentication required."})
        self.get_repository.assert_not_called()

    def test_graph(self):
        """The graph is built from all four collections."""
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.repository.calls, ["hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"])
        body = response.json()
        self.assertEqual(
            [node["id"] for node in body["nodes"]],
            ["kraken:any", f"host:{HOST_ID}", f"sensor:generic:{SENSOR_ID}", "channel:sensors/dmm"],
        )
        self.assertEqual(body["stats"]["edges"], 3)

    def test_database_unavailable(self):
        """A database outage is reported as 503, to admins with the reason."""
        self.client.force_login(self.admin)
        for exc, expected in (
            (
                DatabaseUnavailable("timeout"),
                {"error": "The configuration database is unavailable.", "details": "timeout"},
            ),
            (DatabaseUnavailable(), {"error": "The configuration database is unavailable."}),
        ):
            self.get_repository.side_effect = exc
            with self.assertLogs("configdb.views", "WARNING") as logs:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), expected)
            # Logged like the errors of the configuration API, see configdb.views.database_error_response
            self.assertEqual(logs.output, [f"WARNING:configdb.views:The configuration database is unavailable: {exc}"])

    @override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"host": "mongodb://u:s%40cret@db"})
    def test_database_unavailable_hides_password(self):
        """The password in a URI echoed by pymongo is not returned; other text is left alone (no guessing oracle)."""
        isolate_settings(self)
        self.client.force_login(self.admin)
        self.get_repository.side_effect = DatabaseUnavailable("mongodb://u:s%40cret@db: s@cret")
        response = self.client.get(self.url)
        self.assertEqual(response.json()["details"], "mongodb://u:********@db: s@cret")

    def test_database_refused(self):
        """A request the database refuses is reported as 502, to admins with the reason."""
        refused = DatabaseRefused("The configuration database refused the request: not primary.")
        self.enterContext(mock.patch.object(self.repository, "list", side_effect=refused))
        for user in (self.admin, self.user):
            self.client.force_login(user)
            with self.assertLogs("configdb.views", "WARNING") as logs:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 502)
            self.assertEqual("not primary" in response.json()["error"], user is self.admin)
            self.assertEqual(logs.output, [f"WARNING:configdb.views:{refused}"])

    def test_database_unavailable_without_reason(self):
        """Users who are no admins do not get the reason of an outage: it names the servers."""
        self.client.force_login(self.user)
        self.get_repository.side_effect = DatabaseUnavailable("db.example.com:27017: timeout")
        with self.assertLogs("configdb.views", "WARNING"):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, "db.example.com", status_code=503)

    def test_database_unavailable_while_listing(self):
        """An outage during a query is reported as 503 as well."""
        self.client.force_login(self.user)
        self.enterContext(mock.patch.object(self.repository, "list", side_effect=DatabaseUnavailable("lost")))
        self.assertEqual(self.client.get(self.url).status_code, 503)

    def test_methods(self):
        """Only GET is allowed."""
        self.client.force_login(self.user)
        for method in ("post", "put", "patch", "delete", "head", "options"):
            self.assertEqual(getattr(self.client, method)(self.url).status_code, 405)

    @override_settings(KRAKEN_CONFIG_DATABASE=DEFAULT_CONFIG_DATABASE | {"host": "mongodb://db.example.com:99999"})
    def test_invalid_host(self):
        """A host that the driver refuses, so that no client can be created, is reported as 503 as well."""
        isolate_settings(self)
        reset_repository()
        self.addCleanup(reset_repository)
        self.enterContext(mock.patch("topology.views.get_repository", get_repository))
        self.client.force_login(self.admin)
        with self.assertLogs("configdb", "WARNING"):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "error": "The configuration database is unavailable.",
                "details": "Port must be an integer between 0 and 65535",
            },
        )
