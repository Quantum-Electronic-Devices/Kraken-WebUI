"""Tests of the JSON API of the configuration database."""

import json
from unittest import mock
from uuid import uuid4

import pymongo.errors
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from service.tests.helpers import DEFAULT_CONFIG_DATABASE, isolate_settings

from .fixtures import generic_data, host_data, make_repository


class ApiTestCase(TestCase):
    """Logs in a staff user and replaces the database by an in-memory one."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("admin", password="password", is_staff=True)
        self.client.force_login(self.user)
        self.repository = make_repository()
        patcher = mock.patch("configdb.views.get_repository", return_value=self.repository)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, method, url, data=None, raw=None):
        """Send a JSON request."""
        body = raw if raw is not None else json.dumps(data)
        return getattr(self.client, method)(url, data=body, content_type="application/json")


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
        self.assertEqual(hosts["form"]["widget"], "fieldset")
        self.assertEqual(hosts["json_schema"]["title"], "SensorHostModel")
        self.assertTrue(hosts["label"] and hosts["description"])


class CollectionViewTests(ApiTestCase):
    """Listing and creating documents."""

    def test_list(self):
        """All documents are listed."""
        host = self.repository.create("hosts", host_data())
        response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"documents": [host]})

    def test_create(self):
        """New documents are created with 201."""
        response = self.send("post", reverse("configdb:collection", args=["hosts"]), host_data())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.repository.list("hosts"), [response.json()])
        response = self.send(
            "post", reverse("configdb:collection", args=["generic-sensors"]), generic_data(response.json()["id"])
        )
        self.assertEqual(response.status_code, 201)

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
        self.assertEqual(response.json()["details"], {"fields": ["hostname", "port"]})

        response = self.client.get(reverse("configdb:collection", args=["nope"]))
        self.assertEqual(response.status_code, 404)
        self.assertIn("nope", response.json()["error"])

    def test_database_unavailable(self):
        """Database errors result in 503."""
        self.repository.database = mock.MagicMock()
        self.repository.database.__getitem__.return_value.find.side_effect = pymongo.errors.ServerSelectionTimeoutError(
            "timeout"
        )
        response = self.client.get(reverse("configdb:collection", args=["hosts"]))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "The configuration database is unavailable.", "details": "timeout"})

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

    def test_get(self):
        """A single document is returned."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.host)

    def test_put_and_patch(self):
        """PUT replaces the document, PATCH changes single fields."""
        response = self.send("put", self.url, host_data(port=1, description="Lab"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["port"], response.json()["description"]), (1, "Lab"))
        response = self.send("patch", self.url, {"enabled": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["port"], response.json()["enabled"]), (1, False))
        response = self.send("patch", self.url, {"port": "x"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.send("put", self.url, raw="null").status_code, 400)

    def test_delete(self):
        """Deleted documents are gone."""
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.delete(self.url).status_code, 404)
