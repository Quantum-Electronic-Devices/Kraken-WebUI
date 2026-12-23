"""Tests of the connection tests with fake clients."""

import asyncio
import functools
import smtplib
import socket
import ssl
from unittest import mock

import aiomqtt
import psycopg
import pymongo.errors
from django.test import SimpleTestCase

from service import connection
from service.connection import check_config_database, check_data_database, check_mqtt
from service.tests.fake_postgres import FakeServer
from service.tests.helpers import SERVER_RESPONSE_PARTS, refused_by_server

CONFIG_DATABASE = {
    "host": "mongodb://db:27017",
    "username": "kraken",
    "password": "secret",
    "database": "sensor_config",
    "timeout": 2.0,
}
MQTT = {
    "hosts": "broker1,broker2:1884",
    "username": "user",
    "password": "",
    "topics": ["#"],
    "history_size": 10,
    "tls_insecure": False,
}


class FakeMongoClient:  # pylint: disable=too-many-instance-attributes
    """A fake MongoClient. ``failing`` creates one whose server cannot be reached."""

    instances: list["FakeMongoClient"] = []
    error: Exception | None = None
    # The result of connectionStatus: by default the user may do everything
    status: dict = {
        "authInfo": {
            "authenticatedUsers": [{"user": "kraken", "db": "admin"}],
            "authenticatedUserPrivileges": [{"resource": {"anyResource": True}, "actions": ["anyAction"]}],
        }
    }
    read_error: Exception | None = None
    # The answer to hello: by default a standalone server
    hello: dict = {"isWritablePrimary": True}

    def __init__(self, host, **options):
        self.host = host
        self.options = options
        self.closed = False
        self.database_name = None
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

    def __getitem__(self, name):
        self.database_name = name
        return self

    def list_collection_names(self):
        """Read the collections or raise the read error."""
        if self.read_error is not None:
            raise self.read_error
        return []

    @property
    def admin(self):
        """The admin database."""
        return self

    def command(self, command):
        """Answer hello and connectionStatus."""
        if command == "hello":
            return self.hello
        assert command == {"connectionStatus": 1, "showPrivileges": True}
        return self.status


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

    def test_privileges(self):
        """A user who may not write is reported, with the missing actions; without a login the server is not asked."""

        def client(status):
            def factory(host, **options):
                instance = FakeMongoClient(host, **options)
                instance.status = status
                return instance

            return factory

        def privileges(*items):
            users = [{"user": "kraken", "db": "sensor_config"}]
            return {"authInfo": {"authenticatedUsers": users, "authenticatedUserPrivileges": list(items)}}

        read_only = privileges(
            {"resource": {"db": "sensor_config", "collection": ""}, "actions": ["find", "listCollections"]},
            {"resource": {"db": "sensor_config", "collection": "system.js"}, "actions": ["insert", "update", "remove"]},
            {"resource": {"db": "other", "collection": ""}, "actions": ["insert", "update", "remove"]},
            {"resource": {"cluster": True}, "actions": ["insert"]},
        )
        result = check_config_database(CONFIG_DATABASE, client(read_only))
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["message"],
            "Connected to MongoDB 8.0.4, but the user may not change the database sensor_config (missing: insert, "
            "update, remove). Grant it the role readWrite on the database.",
        )
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(FakeMongoClient.instances[-1].database_name, "sensor_config")
        read_write = privileges(
            {"resource": {"db": "", "collection": ""}, "actions": ["find", "insert", "update", "remove"]}
        )
        self.assertTrue(check_config_database(CONFIG_DATABASE, client(read_write))["ok"])
        self.assertTrue(check_config_database(CONFIG_DATABASE, client({"authInfo": {"authenticatedUsers": []}}))["ok"])
        self.assertEqual(check_config_database(CONFIG_DATABASE, client({}))["ok"], True)
        self.assertEqual(check_config_database(CONFIG_DATABASE, client(privileges({})))["ok"], False)

    def test_secondary(self):
        """A secondary member of a replica set is reported, with the primary if known; a primary is fine."""

        def client(hello):
            def factory(host, **options):
                instance = FakeMongoClient(host, **options)
                instance.hello = hello
                return instance

            return factory

        secondary = {"setName": "rs0", "isWritablePrimary": False, "secondary": True, "primary": "db1:27017"}
        result = check_config_database(CONFIG_DATABASE, client(secondary))
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["message"],
            "Connected to MongoDB 8.0.4, but to a secondary member of the replica set rs0, which cannot save changes. "
            "Connect to the replica set instead: remove directConnection=true from the host, or list its members with "
            "?replicaSet=rs0. The primary is db1:27017.",
        )
        self.assertGreaterEqual(result["latency_ms"], 0)
        result = check_config_database(CONFIG_DATABASE, client({"setName": "rs0", "isWritablePrimary": False}))
        self.assertTrue(result["message"].endswith("?replicaSet=rs0."))
        self.assertTrue(
            check_config_database(CONFIG_DATABASE, client({"setName": "rs0", "isWritablePrimary": True}))["ok"]
        )

    def test_refused(self):
        """The server requires a login or the login fails: the reason is reported; the client is closed."""

        def factory(error):
            def create(host, **options):
                instance = FakeMongoClient(host, **options)
                instance.read_error = error
                return instance

            return create

        error = pymongo.errors.OperationFailure("x", 13, {"errmsg": "Command listCollections requires authentication"})
        result = check_config_database(CONFIG_DATABASE, factory(error))
        self.assertEqual(
            result,
            {
                "ok": False,
                "message": "Connected, but the configuration database refused the request: Command listCollections "
                "requires authentication",
                "latency_ms": None,
                "warning": False,
            },
        )
        self.assertTrue(FakeMongoClient.instances[-1].closed)
        result = check_config_database(
            CONFIG_DATABASE, factory(pymongo.errors.OperationFailure("Authentication failed.", 18))
        )
        self.assertEqual(
            result["message"], "Connected, but the configuration database refused the request: Authentication failed."
        )
        result = check_config_database(
            CONFIG_DATABASE, factory(refused_by_server("Command find requires authentication"))
        )
        self.assertEqual(
            result["message"],
            "Connected, but the configuration database refused the request: Command find requires authentication",
        )
        for part in SERVER_RESPONSE_PARTS:
            self.assertNotIn(part, result["message"])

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
        self.assertIn("No servers found yet", result["message"])
        self.assertTrue(FakeMongoClient.instances[0].closed)

    def test_failure_shortened(self):
        """Of a failed server selection, only the error of each server is reported."""
        timeouts = "(configured timeouts: socketTimeoutMS: 2000.0ms, connectTimeoutMS: 2000.0ms)"
        topology = ", Timeout: 2.0s, Topology Description: <TopologyDescription servers: [error=AutoReconnect('a, b')]>"
        cases = {
            f"db:27017: [Errno 111] Connection refused {timeouts}{topology}": (
                'connection to server at "db", port 27017 failed: Connection refused'
            ),
            f"[::1]:1: [Errno -2] Name or service not known {timeouts},db2:2: timed out {timeouts}{topology}": (
                'connection to server at "::1", port 1 failed: Name or service not known (2 attempts)'
            ),
            f'No replica set members match selector "Primary()"{topology}': (
                'No replica set members match selector "Primary()"'
            ),
        }
        for error, expected in cases.items():

            def factory(host, error=error, **options):
                raise pymongo.errors.ServerSelectionTimeoutError(error)

            result = check_config_database(CONFIG_DATABASE, factory)
            self.assertEqual(result["message"], f"Cannot connect to the configuration database: {expected}", error)

    def test_invalid_host(self):
        """An error creating the client is reported, too."""

        def factory(host, **options):
            raise pymongo.errors.InvalidURI("Invalid URI scheme")

        result = check_config_database(CONFIG_DATABASE, factory)
        self.assertEqual(result["ok"], False)
        self.assertIn("Invalid URI scheme", result["message"])

    def test_failure_without_server_response(self):
        """The response of the server that pymongo appends to the text of other errors is left out."""
        details = refused_by_server("connection reset").details

        def factory(host, **options):
            raise pymongo.errors.AutoReconnect(f"connection reset, full error: {details}")

        result = check_config_database(CONFIG_DATABASE, factory)
        self.assertEqual(
            result["message"], "Cannot connect to the configuration database: AutoReconnect: connection reset"
        )


DATA_DATABASE = {"host": "pg", "username": "kraken", "password": "secret", "database": "sensors", "timeout": 5.0}


class DataDatabaseTests(SimpleTestCase):
    """The connection test of the sensor data database."""

    def test_success(self):
        """The server version is returned; the connection is closed."""
        server = FakeServer()
        result = check_data_database(DATA_DATABASE, server.connect)
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "Connected to PostgreSQL 16.4.")
        self.assertFalse(result["warning"])
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(server.connections[0].options["user"], "kraken")
        self.assertEqual(server.connections[0].options["port"], 5432)
        self.assertTrue(server.connections[0].closed)

    def test_timeout_capped(self):
        """The test waits at most MAX_TEST_TIMEOUT."""
        server = FakeServer()
        check_data_database(DATA_DATABASE | {"timeout": 60.0}, server.connect)
        self.assertEqual(server.connections[0].options["connect_timeout"], 10)

    def test_no_host(self):
        """Without a host, nothing is connected."""
        result = check_data_database(DATA_DATABASE | {"host": None}, FakeServer().connect)
        self.assertEqual(
            result, {"ok": False, "message": "No host is configured.", "latency_ms": None, "warning": False}
        )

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

    def test_data_not_readable(self):
        """Without SELECT on sensor_data the test succeeds and says what is missing."""
        result = check_data_database(DATA_DATABASE, FakeServer(reads_data=False).connect)
        self.assertTrue(result["ok"])
        self.assertTrue(result["warning"])
        self.assertIn("Connected to PostgreSQL 16.4. The user lacks SELECT on the table sensor_data", result["message"])

    def test_failure(self):
        """A failed connection and an invalid host are reported."""
        result = check_data_database(DATA_DATABASE, FakeServer(down=True).connect)
        self.assertEqual(result["message"], "Cannot connect to the sensor data database: connection refused")
        result = check_data_database(DATA_DATABASE | {"host": "a b"}, FakeServer().connect)
        self.assertIn("ValueError: Must be a hostname", result["message"])

    def test_failure_shortened(self):
        """libpq's hint and the repeated failures of several addresses are left out, the attempts are counted."""
        refused = 'connection failed: connection to server at "{0}", port 5433 failed: Connection refused'
        hint = "\tIs the server running on that host and accepting TCP/IP connections?"
        single = f"{refused.format('127.0.0.1')}\n{hint}"
        several = "\n".join(
            [
                refused.format("127.0.0.1"),
                hint,
                "Multiple connection attempts failed. All failures were:",
                f"- host: 'localhost', port: 5433, hostaddr: '::1': {refused.format('::1')}",
                hint,
                f"- host: 'localhost', port: 5433, hostaddr: '127.0.0.1': {refused.format('127.0.0.1')}",
                hint,
            ]
        )
        prefix = "Cannot connect to the sensor data database: "
        expected = 'connection to server at "127.0.0.1", port 5433 failed: Connection refused'
        for error, message in (
            (single, expected),
            (several, f"{expected} (2 attempts)"),
            ("", "OperationalError"),
        ):
            with self.subTest(message=message):
                server = mock.Mock(side_effect=psycopg.OperationalError(error))
                self.assertEqual(check_data_database(DATA_DATABASE, server)["message"], prefix + message)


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

    async def test_tls(self):
        """A broker with TLS is tested with TLS."""
        result = await check_mqtt(MQTT | {"hosts": "mqtts://broker2"}, FakeMqttClient)
        self.assertTrue(result["ok"])
        self.assertFalse(result["warning"])
        self.assertEqual(FakeMqttClient.instances[0].kwargs["tls_context"].verify_mode, ssl.CERT_REQUIRED)

    async def test_insecure(self):
        """A certificate that was not checked is a warning; without TLS there is none to check."""
        for hosts, tls in (("mqtts://broker2", True), ("broker2", False)):
            with self.subTest(hosts):
                result = await check_mqtt(MQTT | {"hosts": hosts, "tls_insecure": True}, FakeMqttClient)
                self.assertEqual((result["ok"], result["warning"]), (True, tls))
                self.assertEqual("not checked" in result["message"], tls)
                context = FakeMqttClient.instances[-1].kwargs["tls_context"]
                self.assertEqual(context.verify_mode if context else None, ssl.CERT_NONE if tls else None)

    async def test_invalid_hosts(self):
        """An invalid broker list is reported."""
        result = await check_mqtt(MQTT | {"hosts": None}, FakeMqttClient)
        self.assertEqual(result["ok"], False)
        self.assertIn("not a valid hostname", result["message"])
        self.assertEqual(FakeMqttClient.instances, [])


class FakeSmtp:  # pylint: disable=missing-function-docstring,unused-argument
    """An SMTP client that records its calls; `error` is raised by the step named in `fail`."""

    instances: list["FakeSmtp"] = []

    def __init__(
        self, host, port, timeout, context=None, fail=None, error=None
    ):  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.fail, self.error = fail, error
        self.calls: list[tuple] = []
        FakeSmtp.instances.append(self)
        self._step("connect")

    def _step(self, name, *args):
        self.calls.append((name, *args))
        if self.fail == name:
            raise self.error

    def starttls(self, context):
        self._step("starttls")

    def login(self, username, password):
        self._step("login", username, password)

    def close(self):
        self.calls.append(("close",))


SMTP_CONFIG = {
    "host": "smtp.example.com",
    "port": 587,
    "security": "STARTTLS",
    "username": "mailer",
    "password": "pw",
    "sender": "kraken@example.com",
    "timeout": 30.0,
}


class EmailTests(SimpleTestCase):
    """The connection test of the SMTP server."""

    def setUp(self):
        FakeSmtp.instances.clear()

    def check(self, fail=None, error=None, **config):
        """Run the test with a fake client."""
        factory = functools.partial(FakeSmtp, fail=fail, error=error)
        return connection.check_email(SMTP_CONFIG | config, smtp_factory=factory)

    def test_starttls(self):
        """Connect, upgrade, sign in and close; the timeout is capped."""
        result = self.check()
        self.assertEqual(result["message"], "Connected to smtp.example.com:587 with STARTTLS, signed in as mailer.")
        self.assertTrue(result["ok"])
        client = FakeSmtp.instances[0]
        self.assertEqual(client.timeout, connection.MAX_TEST_TIMEOUT)
        self.assertEqual([call[0] for call in client.calls], ["connect", "starttls", "login", "close"])
        self.assertEqual(client.calls[2], ("login", "mailer", "pw"))

    def test_ssl_without_login(self):
        """SSL gets a TLS context; without a username, nobody signs in."""
        result = self.check(security="SSL", port=465, username=None, password=None, timeout=3.0)
        self.assertEqual(result["message"], "Connected to smtp.example.com:465 with SSL.")
        client = FakeSmtp.instances[0]
        self.assertIsInstance(client.context, ssl.SSLContext)
        self.assertEqual(client.timeout, 3.0)
        self.assertEqual([call[0] for call in client.calls], ["connect", "close"])

    def test_plain(self):
        """Without encryption, the connection is not upgraded."""
        result = self.check(security="NONE", port=25, password=None)
        self.assertEqual(result["message"], "Connected to smtp.example.com:25 without encryption, signed in as mailer.")
        self.assertEqual(FakeSmtp.instances[0].calls[1], ("login", "mailer", ""))

    def test_failures(self):
        """No host, refused credentials, a reply of the server and other errors."""
        self.assertEqual(
            self.check(host=None),
            {"ok": False, "message": "No SMTP server is set.", "latency_ms": None, "warning": False},
        )
        refused = smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad credentials")
        result = self.check(fail="login", error=refused)
        self.assertEqual(
            result["message"],
            "Connected to the SMTP server smtp.example.com:587, but the server refused the username or password "
            "(535 5.7.8 Bad credentials).",
        )
        self.assertEqual(FakeSmtp.instances[-1].calls[-1], ("close",))
        prefix = "Cannot connect to the SMTP server smtp.example.com:587: "
        reply = smtplib.SMTPResponseException(454, "TLS not available")
        self.assertEqual(
            self.check(fail="starttls", error=reply)["message"], prefix + "the server replied 454 TLS not available."
        )
        unknown = socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        self.assertEqual(
            self.check(fail="connect", error=unknown)["message"],
            prefix + "the hostname smtp.example.com is unknown.",
        )
        self.assertEqual(
            self.check(fail="connect", error=ConnectionRefusedError(111, "Connection refused"))["message"],
            prefix + "the server refused the connection (check the port).",
        )

    def test_default_clients(self):
        """Without a factory, smtplib connects."""
        with (
            mock.patch("service.connection.smtplib.SMTP_SSL") as ssl_client,
            mock.patch("service.connection.smtplib.SMTP") as plain,
        ):
            connection.check_email(SMTP_CONFIG | {"security": "SSL"})
            connection.check_email(SMTP_CONFIG)
        ssl_client.assert_called_once()
        plain.assert_called_once_with("smtp.example.com", 587, timeout=connection.MAX_TEST_TIMEOUT)
