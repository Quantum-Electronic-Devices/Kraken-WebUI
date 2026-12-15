"""Tests of the JSON API of the configuration database."""

import asyncio
import gzip
import json
from collections.abc import AsyncIterator
from unittest import mock
from uuid import uuid4

import pymongo.errors
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User  # pylint: disable=imported-auth-user  # For the type hints
from django.http import StreamingHttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse

from configdb import views
from configdb.changes import (
    change_event,
    get_change_hub,
    lookup_writer,
    reset_change_hub,
    reset_event,
    status_event,
)
from configdb.schema import COLLECTIONS
from core.subscription import close_all_subscriptions
from realtime.tests.test_views import parse_events
from service.tests.helpers import DEFAULT_CONFIG_DATABASE, isolate_settings

from .fixtures import generic_data, host_data, make_repository, tinkerforge_data


class ApiTestCase(TestCase):
    """Logs in a staff user and replaces the database by an in-memory one."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("admin", password="password", is_staff=True)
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
        self.assertEqual(collections["tinkerforge-sensors"]["unique_among"], "")
        self.assertEqual(hosts["form"]["widget"], "fieldset")
        self.assertEqual(hosts["json_schema"]["title"], "SensorHostModel")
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
        self.assertEqual(lookup_writer("hosts", response.json()["id"], revision), "admin")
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
        self.assertEqual(response.json()["details"], {"fields": ["hostname", "port"], "among": "enabled hosts"})
        self.assertEqual(response.json()["error"], "Another of the enabled hosts has the same hostname, port.")
        # A disabled host may share the hostname and port, but enabling it fails
        response = self.send("post", url, host_data(enabled=False))
        self.assertEqual(response.status_code, 201)
        detail = reverse("configdb:document", args=["hosts", response.json()["id"]])
        etag = f'"{response.json()["_revision"]}"'
        self.assertEqual(self.send("patch", detail, {"enabled": True}, If_Match=etag).status_code, 409)
        # Fields that are unique among all documents
        url = reverse("configdb:collection", args=["tinkerforge-sensors"])
        self.assertEqual(self.send("post", url, tinkerforge_data()).status_code, 201)
        response = self.send("post", url, tinkerforge_data())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["details"], {"fields": ["uid"]})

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
        self.assertEqual(lookup_writer("hosts", self.host["id"], response.json()["_revision"]), "admin")
        revision = response.json()["_revision"]  # Unquoted is accepted too
        response = self.send("patch", self.url, {"enabled": False, "_revision": "ignored"}, If_Match=revision)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["port"], response.json()["enabled"]), (1, False))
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
        self.assertEqual(lookup_writer("hosts", self.host["id"], None), "admin")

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
        current = self.repository.update("hosts", self.host["id"], {"label": "theirs"}, partial=True, user="alice")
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
        self.repository.database[COLLECTIONS["hosts"].collection].update_one({}, {"$set": {"label": "mongosh"}})
        response = self.send("patch", self.url, {}, If_Match=current["_revision"])
        self.assertEqual(response.status_code, 412)
        self.assertIsNone(response.json()["details"]["changed_by"])
        self.assertEqual(response.json()["details"]["document"]["label"], "mongosh")

    def test_not_found(self):
        """A missing document is reported as 404, even with a revision."""
        url = reverse("configdb:document", args=["hosts", uuid4()])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.send("patch", url, {}, If_Match=self.etag).status_code, 404)
        self.assertEqual(self.client.delete(url, headers={"If-Match": self.etag}).status_code, 404)


class StreamTests(TestCase):
    """The Server-Sent Events stream of the changes."""

    # Created in setUpTestData()
    user: User

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("viewer", password="secret")

    def setUp(self):
        reset_change_hub()
        self.addCleanup(reset_change_hub)
        patcher = mock.patch.object(views, "ensure_watcher_started")
        self.ensure_watcher_started = patcher.start()
        self.addCleanup(patcher.stop)
        timing = mock.patch.multiple(views, KEEPALIVE_INTERVAL=0.05, STATUS_TIMEOUT=0.01)
        timing.start()
        self.addCleanup(timing.stop)

    async def open_stream(self):
        """Log in as a read-only user, open the stream and consume the retry field."""
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get(reverse("configdb:stream"))
        self.assertEqual(response.status_code, 200)
        assert isinstance(response, StreamingHttpResponse)
        content = response.streaming_content
        assert isinstance(content, AsyncIterator)
        self.assertEqual(await anext(content), b"retry: 5000\n\n")
        return response, content

    async def test_anonymous(self):
        """Anonymous users get 401, other methods 405."""
        response = await self.async_client.get(reverse("configdb:stream"))
        self.assertEqual(response.status_code, 401)
        await self.async_client.aforce_login(self.user)
        self.assertEqual((await self.async_client.post(reverse("configdb:stream"))).status_code, 405)
        self.ensure_watcher_started.assert_not_called()

    async def test_headers_and_status(self):
        """The response is an uncached, unbuffered event stream starting with the current status."""
        get_change_hub().publish(status_event(True))
        response, content = await self.open_stream()
        self.assertEqual(response["Content-Type"], "text/event-stream")
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertEqual(response["X-Accel-Buffering"], "no")
        self.ensure_watcher_started.assert_called_once_with()
        self.assertEqual(parse_events(await anext(content)), [("status", {"live": True})])
        await content.aclose()

    async def test_events(self):
        """Changes, resets and status changes are streamed; an unchanged status is not repeated."""
        hub = get_change_hub()
        _, content = await self.open_stream()
        # The watcher has not reported a status yet
        self.assertEqual(
            parse_events(await anext(content)),
            [("status", {"live": False, "reason": "Connecting to the configuration database."})],
        )
        hub.publish(status_event(False, "Connecting to the configuration database."))
        hub.publish(status_event(True))
        hub.publish(change_event("delete", "hosts", "a", None, "alice"))
        hub.publish(reset_event())
        events = parse_events(await anext(content))
        self.assertEqual([name for name, _ in events], ["status", "change", "reset"])
        self.assertEqual(events[1][1]["user"], "alice")
        await content.aclose()

    async def test_aclose_unsubscribes(self):
        """Closing the generator unsubscribes from the hub."""
        stream = views.event_stream()
        await anext(stream)
        self.assertEqual(get_change_hub().subscriber_count, 1)
        await stream.aclose()
        self.assertEqual(get_change_hub().subscriber_count, 0)

    async def test_first_status_is_awaited(self):
        """A stream opened right after the watcher was started waits shortly for its first status."""
        hub = get_change_hub()
        asyncio.get_running_loop().call_later(0.001, hub.publish, status_event(True))
        with mock.patch.object(views, "STATUS_TIMEOUT", 1):
            _, content = await self.open_stream()
            self.assertEqual(parse_events(await anext(content)), [("status", {"live": True})])
        hub.publish(status_event(True))
        self.assertEqual(await anext(content), b": keepalive\n\n")
        await content.aclose()

    async def test_keepalive_and_close(self):
        """A comment is sent if there is no event; the stream ends when the hub is closed."""
        get_change_hub().publish(status_event(True))
        _, content = await self.open_stream()
        await anext(content)
        self.assertEqual(await anext(content), b": keepalive\n\n")
        get_change_hub().publish(reset_event())
        self.assertEqual(parse_events(await anext(content)), [("reset", {})])
        asyncio.get_running_loop().call_later(0.001, get_change_hub().close)
        with self.assertRaises(StopAsyncIteration):
            await anext(content)

    async def test_shutdown_before_subscribing(self):
        """
        A stream that subscribes after the server started to shut down ends at once, so the shutdown does not wait for
        it: the response starts after the view returned, e.g. when the request came in just before the shutdown.
        """
        get_change_hub().publish(status_event(True))
        _, content = await self.open_stream()  # Subscribed: the stream ends with its subscription
        await anext(content)
        stream = views.event_stream()  # Not subscribed yet
        close_all_subscriptions()  # The signal handler of the server, see core.shutdown
        self.assertEqual([chunk async for chunk in content], [])
        chunks = [chunk async for chunk in stream]
        self.assertEqual(chunks[0], "retry: 5000\n\n")
        self.assertEqual(parse_events(chunks[1].encode()), [("status", {"live": True})])
        self.assertEqual(len(chunks), 2)
        self.assertEqual(get_change_hub().subscriber_count, 0)

    async def test_disconnect_unsubscribes(self):
        """A client disconnect cancels the stream, which unsubscribes from the hub."""
        _, content = await self.open_stream()
        await anext(content)
        task = asyncio.create_task(anext(content))
        await asyncio.sleep(0.001)
        self.assertEqual(get_change_hub().subscriber_count, 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(get_change_hub().subscriber_count, 0)

    def test_url(self):
        """The stream is not taken for a collection."""
        self.assertEqual(reverse("configdb:stream"), "/api/config/stream/")
