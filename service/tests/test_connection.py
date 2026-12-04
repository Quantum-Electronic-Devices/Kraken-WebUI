"""Tests of the connection tests with fake clients."""

import asyncio

import aiomqtt
import pymongo.errors
from django.test import SimpleTestCase

from configdb.tests.fake_postgres import FakeServer
from service.connection import check_config_database, check_data_database, check_mqtt

CONFIG_DATABASE = {
    "host": "mongodb://db:27017",
    "username": "kraken",
    "password": "secret",
    "database": "sensor_config",
    "timeout": 2.0,
}
MQTT = {"hosts": "broker1,broker2:1884", "username": "user", "password": "", "topics": ["#"], "history_size": 10}


class FakeMongoClient:
    """A fake MongoClient. ``failing`` creates one whose server cannot be reached."""

    instances: list["FakeMongoClient"] = []
    error: Exception | None = None

    def __init__(self, host, **options):
        self.host = host
        self.options = options
        self.closed = False
        FakeMongoClient.instances.append(self)

    @classmethod
    def failing(cls, host, **options):
        """Create a client whose server selection times out."""
        client = cls(host, **options)
        client.error = pymongo.errors.ServerSelectionTimeoutError("No servers found yet")
        return client

    def server_info(self):
        """Return the server version or raise the error."""
        if self.error is not None:
            raise self.error
        return {"version": "8.0.4"}

    def close(self):
        """Record the close."""
        self.closed = True


class FakeMqttClient:
    """A fake aiomqtt client. ``behaviour`` maps hostnames to an exception to raise or "hang"."""

    instances: list["FakeMqttClient"] = []
    behaviour: dict[str, object] = {}

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        FakeMqttClient.instances.append(self)

    async def __aenter__(self):
        action = self.behaviour.get(self.kwargs["hostname"])
        if action == "hang":
            await asyncio.Event().wait()
        if isinstance(action, Exception):
            raise action
        return self

    async def __aexit__(self, *exc_info):
        return None


class ConfigDatabaseTests(SimpleTestCase):
    """The connection test of the configuration database."""

    def setUp(self):
        FakeMongoClient.instances.clear()

    def test_success(self):
        """The server version and the latency are returned; the client is closed."""
        result = check_config_database(CONFIG_DATABASE, FakeMongoClient)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "Connected to MongoDB 8.0.4.")
        self.assertGreaterEqual(result["latency_ms"], 0)
        client = FakeMongoClient.instances[0]
        self.assertEqual(client.host, "mongodb://db:27017")
        self.assertEqual(
            client.options,
            {
                "serverSelectionTimeoutMS": 2000,
                "connectTimeoutMS": 2000,
                "socketTimeoutMS": 2000,
                "username": "kraken",
                "password": "secret",
            },
        )
        self.assertTrue(client.closed)

    def test_timeout_is_capped(self):
        """Long timeouts are capped and credentials are only passed if set."""
        check_config_database(CONFIG_DATABASE | {"timeout": 60, "username": None, "password": ""}, FakeMongoClient)
        options = FakeMongoClient.instances[0].options
        self.assertEqual(options["serverSelectionTimeoutMS"], 10000)
        self.assertNotIn("username", options)
        self.assertNotIn("password", options)

    def test_credentials_in_host(self):
        """Credentials in the host replace the separate username and password."""
        check_config_database(CONFIG_DATABASE | {"host": "mongodb://u:pw@db"}, FakeMongoClient)
        options = FakeMongoClient.instances[0].options
        self.assertNotIn("username", options)
        self.assertNotIn("password", options)

    def test_failure_hides_passwords(self):
        """Passwords in URIs echoed by pymongo are not returned; other text is left alone (no guessing oracle)."""

        def factory(host, **options):
            raise pymongo.errors.InvalidURI(f"Cannot parse {host} (secret, s@cret)")

        result = check_config_database(CONFIG_DATABASE | {"host": "mongodb://u:s%40cret@db"}, factory)
        self.assertEqual(
            result["message"],
            "Cannot connect to the configuration database: InvalidURI: Cannot parse mongodb://u:********@db "
            "(secret, s@cret)",
        )

    def test_failure(self):
        """A failed connection is reported; the client is closed."""
        result = check_config_database(CONFIG_DATABASE, FakeMongoClient.failing)
        self.assertEqual(result["ok"], False)
        self.assertIsNone(result["latency_ms"])
        self.assertIn("ServerSelectionTimeoutError: No servers found yet", result["message"])
        self.assertTrue(FakeMongoClient.instances[0].closed)

    def test_invalid_host(self):
        """An error creating the client is reported, too."""

        def factory(host, **options):
            raise pymongo.errors.InvalidURI("Invalid URI scheme")

        result = check_config_database(CONFIG_DATABASE, factory)
        self.assertEqual(result["ok"], False)
        self.assertIn("Invalid URI scheme", result["message"])


DATA_DATABASE = {"host": "pg", "username": "kraken", "password": "secret", "database": "sensors"}


class DataDatabaseTests(SimpleTestCase):
    """The connection test of the sensor data database."""

    def test_success(self):
        """The server version is returned; the connection is closed."""
        server = FakeServer()
        result = check_data_database(DATA_DATABASE, server.connect)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "Connected to PostgreSQL 16.4.")
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(server.connections[0].options["user"], "kraken")
        self.assertEqual(server.connections[0].options["port"], 5432)
        self.assertTrue(server.connections[0].closed)

    def test_no_host(self):
        """Without a host, nothing is connected."""
        result = check_data_database(DATA_DATABASE | {"host": None}, FakeServer().connect)
        self.assertEqual(result, {"ok": False, "message": "No host is configured.", "latency_ms": None})

    def test_no_table(self):
        """A database without the table sensors is reported."""
        result = check_data_database(DATA_DATABASE, FakeServer(has_table=False).connect)
        self.assertEqual(result["message"], "Connected, but the database 'sensors' has no table sensors.")

    def test_missing_privileges(self):
        """A user that cannot write the table is reported."""
        result = check_data_database(
            DATA_DATABASE | {"username": None, "password": ""}, FakeServer(privileged=False).connect
        )
        self.assertFalse(result["ok"])
        self.assertIn("lacks SELECT, INSERT or UPDATE", result["message"])

    def test_failure(self):
        """A failed connection and an invalid host are reported."""
        result = check_data_database(DATA_DATABASE, FakeServer(down=True).connect)
        self.assertEqual(
            result["message"], "Cannot connect to the sensor data database: OperationalError: connection refused"
        )
        result = check_data_database(DATA_DATABASE | {"host": "a b"}, FakeServer().connect)
        self.assertIn("ValueError: Must be a hostname", result["message"])


class MqttTests(SimpleTestCase):
    """The connection test of the MQTT brokers."""

    def setUp(self):
        FakeMqttClient.instances.clear()
        FakeMqttClient.behaviour = {}

    async def test_success(self):
        """The first broker that accepts the connection is reported."""
        FakeMqttClient.behaviour = {"broker1": aiomqtt.MqttError("Connection refused")}
        result = await check_mqtt(MQTT, FakeMqttClient)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "Connected to MQTT broker broker2:1884.")
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual([client.kwargs["hostname"] for client in FakeMqttClient.instances], ["broker1", "broker2"])
        kwargs = FakeMqttClient.instances[1].kwargs
        self.assertEqual((kwargs["port"], kwargs["username"], kwargs["password"]), (1884, "user", None))
        self.assertTrue(kwargs["identifier"].startswith("kraken-webui-test-"))

    async def test_failure_and_timeout(self):
        """Errors and timeouts of all brokers are reported."""
        FakeMqttClient.behaviour = {"broker1": "hang", "broker2": OSError("unreachable")}
        result = await check_mqtt(MQTT, FakeMqttClient, timeout=0.01)
        self.assertEqual(result["ok"], False)
        self.assertIsNone(result["latency_ms"])
        self.assertIn("broker1:1883: timed out after 0.01 s", result["message"])
        self.assertIn("broker2:1884: OSError: unreachable", result["message"])

    async def test_invalid_hosts(self):
        """An invalid broker list is reported."""
        result = await check_mqtt(MQTT | {"hosts": None}, FakeMqttClient)
        self.assertEqual(result["ok"], False)
        self.assertIn("not a valid hostname", result["message"])
        self.assertEqual(FakeMqttClient.instances, [])
