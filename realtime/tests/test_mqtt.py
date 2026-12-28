"""Tests of the MQTT listener. A fake client replaces aiomqtt, no broker is needed."""

import asyncio
import json
import math
import ssl
from types import SimpleNamespace
from unittest import mock

import aiomqtt
from django.test import SimpleTestCase, override_settings

from realtime import events, mqtt
from realtime.hosts import Broker, format_host, format_server, parse_host, parse_hosts, parse_server
from realtime.hub import LiveDataHub, get_hub, reset_hub
from realtime.mqtt import (
    InvalidPayloadError,
    ListenerState,
    MqttListener,
    ensure_listener_started,
    get_listener_status,
    get_presence,
    parse_payload,
    restart_listener,
    stop_listener,
)
from service.tests.helpers import isolate_settings

UUID = "00000000-0000-0000-0000-000000000001"
MQTT_SETTINGS = {
    "hosts": "broker1,broker2:1884",
    "username": "user",
    "password": "secret",
    "topics": ["sensors/#"],
    "history_size": 10,
    "tls_insecure": False,
}


def payload(**kwargs):
    """Create a valid JSON payload as sent by the daemon."""
    data = {"timestamp": 1700000000.5, "uuid": UUID, "sid": 0, "value": 21.5, "unit": "°C"} | kwargs
    return json.dumps(data).encode()


def message(topic, data):
    """Create a fake MQTT message."""
    return SimpleNamespace(topic=aiomqtt.Topic(topic), payload=data)


async def wait_until(predicate, timeout=2.0):
    """Wait until the predicate is true."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.001)


class FakeClient:
    """
    A fake aiomqtt client following a script.

    The script is a dict with the optional keys ``connect_error`` (raised when connecting), ``messages`` (delivered
    after connecting), ``error`` (raised after the messages) and ``hang`` (block after the messages).
    """

    def __init__(self, script, **kwargs):
        self.script = script
        self.kwargs = kwargs
        self.subscriptions = []
        self.published = []

    async def __aenter__(self):
        if "connect_error" in self.script:
            raise self.script["connect_error"]
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def subscribe(self, topic, qos):
        """Record the subscription."""
        self.subscriptions.append((topic, qos))

    async def publish(self, topic, payload=None, qos=0):  # pylint: disable=redefined-outer-name  # aiomqtt's name
        """Record the message published."""
        self.published.append((topic, payload, qos))

    @property
    def messages(self):
        """Deliver the scripted messages."""

        async def generator():
            for msg in self.script.get("messages", []):
                yield msg
            if "error" in self.script:
                raise self.script["error"]
            if self.script.get("hang"):
                await asyncio.Event().wait()

        return generator()


class FakeClientFactory:
    """Create fake clients from a list of scripts. After the last script, the connection hangs."""

    def __init__(self, *scripts):
        self.scripts = list(scripts)
        self.clients = []

    def __call__(self, **kwargs):
        script = self.scripts.pop(0) if self.scripts else {"hang": True}
        client = FakeClient(script, **kwargs)
        self.clients.append(client)
        return client


class HostParsingTests(SimpleTestCase):
    """Parsing the MQTT_HOST setting of the daemon."""

    def test_parse_host(self):
        """Hostnames, IPv4 and IPv6 addresses with optional port."""
        good = {
            "example.com": ("example.com", 1883),
            "my-site.org": ("my-site.org", 1883),
            "sub.example.com": ("sub.example.com", 1883),
            "api.dev.example.org": ("api.dev.example.org", 1883),
            "api.example.org.": ("api.example.org.", 1883),
            "xn--caf-dma.com": ("xn--caf-dma.com", 1883),
            "localhost": ("localhost", 1883),
            "broker:0": ("broker", 1883),
            "mqtt-broker.example.com.:8883": ("mqtt-broker.example.com.", 8883),
            "192.168.1.2:1884": ("192.168.1.2", 1884),
            "[2001:0db8:85a3:0000:0000:8a2e:0370:7334]": ("2001:db8:85a3::8a2e:370:7334", 1883),
            "[2001:db8:85a3:0:0:8a2e:370:7334]": ("2001:db8:85a3::8a2e:370:7334", 1883),
            "[2001:db8:85a3::8a2e:370:7334]": ("2001:db8:85a3::8a2e:370:7334", 1883),
            "[da7a:ba5e:da7a:ba5e:da7a:ba5e:da7a:ba5e]:3306": ("da7a:ba5e:da7a:ba5e:da7a:ba5e:da7a:ba5e", 3306),
            "[::1]": ("::1", 1883),
            "[::1]:1884": ("::1", 1884),
            "a" * 63 + ".com": ("a" * 63 + ".com", 1883),
            ("a" * 63 + ".") * 3 + "a" * 61: (("a" * 63 + ".") * 3 + "a" * 61, 1883),  # 253 characters
        }
        for host, parsed in good.items():
            self.assertEqual(parse_host(host), (*parsed, False), msg=host)
        bad = (
            "",
            "bad_domain",
            "-bad.com",
            "bad-.com",
            "[::]",
            "0.0.0.0",
            "999.1.1.1",
            "example.123",
            "[192.168.1.2]",
            "a" * 64 + ".com",  # A label of more than 63 characters
            "mqtt." + "a" * 64 + ".example.com",
            ("a" * 63 + ".") * 3 + "a" * 62,  # 254 characters, one too many
            "a..com",
            "a:b:c",
            "broker:65536",
            "[zz]:1883",
            "bad host",
        )
        for host in bad:
            with self.assertRaises(ValueError, msg=host):
                parse_host(host)

    def test_parse_server(self):
        """A single hostname or IP address with an optional port, e.g. the SMTP server."""
        good = {
            "smtp.example.com": ("smtp.example.com", None),
            "smtp.example.com:465": ("smtp.example.com", 465),
            "smtp.example.com:0": ("smtp.example.com", None),
            "localhost": ("localhost", None),
            "192.168.1.2": ("192.168.1.2", None),
            "192.168.1.2:25": ("192.168.1.2", 25),
            "::1": ("::1", None),
            "2001:DB8::1": ("2001:db8::1", None),
            "[2001:DB8::1]": ("2001:db8::1", None),
            "[::1]:587": ("::1", 587),
        }
        for server, parsed in good.items():
            self.assertEqual(parse_server(server), parsed, msg=server)
            self.assertEqual(parse_server(format_server(*parsed)), parsed, msg=server)
        self.assertEqual(format_server("::1", 587), "[::1]:587")
        self.assertEqual(format_server("::1", None), "::1")
        bad = (
            "",
            "bad host",
            "-smtp",
            "mail_relay",
            "[smtp]",
            "[192.168.1.2]:25",
            "smtp://example.com",
            "smtp.example.com:65536",
            "a" * 64 + ".example.com",  # A label of more than 63 characters
            "mail." + "a" * 64 + ".example.com",
            ("a" * 63 + ".") * 3 + "a" * 62,  # 254 characters, one too many
        )
        for server in bad:
            with self.assertRaisesRegex(ValueError, "not a valid|invalid port", msg=server):
                parse_server(server)
        for server in ("[::]", "::", "0.0.0.0", "0.0.0.0:25"):
            with self.assertRaisesRegex(ValueError, "the unspecified address, not a host", msg=server):
                parse_server(server)

    def test_parse_hosts(self):
        """A comma-separated list of hosts."""
        self.assertEqual(
            parse_hosts("broker1:1883, [::1]:1884,broker2"),
            [("broker1", 1883, False), ("::1", 1884, False), ("broker2", 1883, False)],
        )
        with self.assertRaisesRegex(ValueError, "not a valid hostname or list of hostnames"):
            parse_hosts("broker1,")

    def test_tls(self):
        """The scheme selects TLS and the default port; the broker is shown with it, unencrypted without."""
        good = {
            "mqtts://broker": (("broker", 8883, True), "mqtts://broker:8883"),
            "MQTTS://broker:1883": (("broker", 1883, True), "mqtts://broker:1883"),
            "mqtts://[::1]": (("::1", 8883, True), "mqtts://[::1]:8883"),
            "mqtt://broker": (("broker", 1883, False), "broker:1883"),
        }
        for host, (parsed, text) in good.items():
            with self.subTest(host):
                self.assertEqual(parse_host(host), parsed)
                self.assertEqual(str(parse_host(host)), text)
                self.assertEqual(parse_host(text), parsed)
        for host in ("ws://broker", "mqtts://", "mqtts://mqtts://broker", "mqtts://broker/path"):
            with self.subTest(host), self.assertRaises(ValueError):
                parse_host(host)

    def test_certificate_is_checked(self):
        """With TLS, the certificate and the hostname are checked; without, there is no context."""
        context = parse_host("mqtts://broker").client_args()["tls_context"]
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))
        self.assertIsNone(parse_host("broker").client_args()["tls_context"])

    def test_insecure(self):
        """For testing, the check of the certificate can be turned off. Without TLS, there is still no context."""
        context = parse_host("mqtts://broker").client_args(insecure=True)["tls_context"]
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_NONE, False))
        self.assertIsNone(parse_host("broker").client_args(insecure=True)["tls_context"])

    def test_credentials_are_not_repeated(self):
        """Credentials in the brokers are refused, without the password in the message."""
        with self.assertRaises(ValueError) as caught:
            parse_hosts("mqtts://kraken:s3cret@broker")
        self.assertNotIn("s3cret", str(caught.exception))

    def test_format_host(self):
        """IPv6 addresses are enclosed in brackets."""
        self.assertEqual(format_host(("broker", 1883)), "broker:1883")
        self.assertEqual(format_host(("::1", 1884)), "[::1]:1884")


class PayloadTests(SimpleTestCase):
    """Parsing the data points published by the daemon."""

    def test_valid(self):
        """Bytes, bytearrays and strings are accepted."""
        for data in (payload(), bytearray(payload()), payload().decode()):
            point = parse_payload("a/b", data)
            self.assertEqual(
                (point.topic, point.timestamp, point.value, point.unit, point.uuid, point.sid),
                ("a/b", 1700000000.5, 21.5, "°C", UUID, 0),
            )

    def test_special_values(self):
        """NaN and Infinity tokens, null, strings and integers are accepted, a missing unit is empty."""
        point = parse_payload("a", b'{"timestamp": 1, "uuid": "u", "sid": 1, "value": NaN, "unit": "V"}')
        assert isinstance(point.value, float)
        self.assertTrue(math.isnan(point.value))
        self.assertIsInstance(point.timestamp, float)
        point = parse_payload("a", b'{"timestamp": 1, "uuid": "u", "sid": 1, "value": -Infinity}')
        self.assertEqual((point.value, point.unit), (-math.inf, ""))
        for value in (None, "on", 3, True):
            self.assertEqual(parse_payload("a", payload(value=value)).value, value)

    def test_invalid(self):
        """Invalid payloads raise InvalidPayloadError."""
        invalid = [
            b"\xff",
            42,
            None,
            b"{broken",
            b"[1, 2]",
            payload(timestamp="now"),
            payload(timestamp=True),
            payload(timestamp=None),
            b'{"timestamp": NaN, "uuid": "u", "sid": 0, "value": 1, "unit": ""}',
            payload(sid="0"),
            payload(sid=False),
            payload(uuid=None),
            payload(unit=1),
            payload(value=[1]),
            payload(value={"a": 1}),
            # Numbers and nesting that Python refuses to read: none of them is a JSONDecodeError
            payload(timestamp=10**400),  # Too large for a float
            b'{"timestamp": ' + b"1" * 5000 + b"}",  # More digits than int() converts
            b"[" * 200_000,  # Nested deeper than the JSON decoder goes
        ]
        for data in invalid:
            with self.assertRaises(InvalidPayloadError, msg=data):
                parse_payload("a", data)


class ListenerTests(SimpleTestCase):
    """The MQTT listener with a fake client."""

    databases = {"default"}  # The effective settings read the settings page

    def setUp(self):
        isolate_settings(self)
        self.hub = LiveDataHub(history_size=10)
        patcher = mock.patch.multiple(mqtt, RECONNECT_INTERVAL_MIN=0.001, RECONNECT_INTERVAL_MAX=0.002)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_listener(self, factory, hosts=(Broker("broker1", 1883), Broker("broker2", 1884))):
        """Create a listener using the fake client factory."""
        return MqttListener(
            self.hub, hosts, ["sensors/#", "other/+"], username="user", password="", client_factory=factory
        )

    def test_invalid_arguments(self):
        """Hosts and valid topics are required."""
        with self.assertRaises(ValueError):
            MqttListener(self.hub, [], ["#"])
        with self.assertRaises(ValueError):
            MqttListener(self.hub, [Broker("a", 1)], [])
        with self.assertRaises(ValueError):
            MqttListener(self.hub, [Broker("a", 1)], ["a/#/b"])

    @override_settings(KRAKEN_MQTT=MQTT_SETTINGS)
    def test_from_settings(self):
        """The listener is configured by KRAKEN_MQTT."""
        listener = MqttListener.from_settings(self.hub)
        self.assertEqual(listener.hosts, [Broker("broker1", 1883), Broker("broker2", 1884)])
        self.assertEqual(listener.topics, ["sensors/#"])
        self.assertEqual(listener.status()["brokers"], ["broker1:1883", "broker2:1884"])

    async def test_insecure(self):
        """With MQTT_TLS_INSECURE, the listener warns and does not check the certificate, only for brokers with TLS."""
        for hosts, tls in (("mqtts://broker1", True), ("broker1", False)):
            config = MQTT_SETTINGS | {"hosts": hosts, "tls_insecure": True}
            with self.subTest(hosts), override_settings(KRAKEN_MQTT=config):
                factory = FakeClientFactory()
                with mock.patch("realtime.mqtt.aiomqtt.Client", factory):
                    logs = self.assertLogs if tls else self.assertNoLogs
                    with logs("realtime.mqtt", level="WARNING"):
                        listener = MqttListener.from_settings(self.hub)
                    listener.start()
                    await wait_until(lambda connected=listener: connected.state == ListenerState.CONNECTED)
                    await listener.stop()
                context = factory.clients[0].kwargs["tls_context"]
                self.assertEqual(context.verify_mode if context else None, ssl.CERT_NONE if tls else None)

    async def test_receive_and_reconnect(self):
        """Messages are fed to the hub; on errors the listener rotates through the brokers."""
        factory = FakeClientFactory(
            {
                "messages": [message("sensors/a", payload()), message("sensors/b", b"garbage")],
                "error": aiomqtt.MqttError("Disconnected during message iteration"),
            },
            {"connect_error": aiomqtt.MqttError("[Errno 111] Connection refused")},
            {"connect_error": aiomqtt.MqttError("[Errno 111] Connection refused")},
            {"connect_error": OSError("boom")},
            {"messages": [message("sensors/a", payload(timestamp=1700000001.5, value=float("nan")))]},
        )
        listener = self.make_listener(factory)
        self.assertEqual(listener.status()["state"], "stopped")
        with self.assertLogs("realtime.mqtt", level="DEBUG") as logs:
            task = listener.start()
            self.assertIs(listener.start(), task)  # Starting twice is a no-op
            await wait_until(lambda: len(factory.clients) == 6 and listener.state == ListenerState.CONNECTED)
        self.assertTrue(listener.running)
        hosts = [client.kwargs["hostname"] for client in factory.clients]
        self.assertEqual(hosts, ["broker1", "broker2", "broker1", "broker2", "broker1", "broker2"])
        first = factory.clients[0]
        self.assertEqual(first.kwargs["username"], "user")
        self.assertIsNone(first.kwargs["password"])  # Empty credentials are not sent
        self.assertEqual(first.subscriptions, [("sensors/#", 0), ("other/+", 0), ("nodes/#", 0)])
        # RabbitMQ does not deliver retained messages to wildcard subscriptions: the nodes are asked to publish again
        self.assertEqual(first.published, [("nodes/announce", None, 1)])

        status = listener.status()
        self.assertEqual(status["state"], "connected")
        self.assertTrue(status["connected"])
        self.assertEqual(status["broker"], "broker2:1884")
        self.assertIsNone(status["last_error"])  # Reset after a successful connection
        self.assertIsNotNone(status["last_error_time"])
        self.assertIsNotNone(status["last_message_time"])
        self.assertEqual((status["messages_received"], status["messages_invalid"]), (3, 1))
        channel = self.hub.channels(["sensors/a"])[0]
        self.assertEqual(channel.message_count, 2)
        assert isinstance(channel.last_value, float)
        self.assertTrue(math.isnan(channel.last_value))

        output = "\n".join(logs.output)
        self.assertIn("Dropped 1 invalid MQTT message(s)", output)
        # Repeated errors are only logged once
        self.assertEqual(output.count("Connection refused"), 1)
        self.assertIn("OSError: boom", output)
        self.assertIn("Connection closed", output)

        await listener.stop()
        self.assertFalse(listener.running)
        self.assertEqual(listener.status()["state"], "stopped")
        self.assertIsNone(listener.status()["broker"])
        await listener.stop()  # Stopping twice is a no-op

    async def test_presence(self):
        """Presence messages go to the registry, not the hub; the registry is rebuilt after every reconnect."""
        node, host = "00000000-0000-0000-0000-000000000000", "11111111-2222-4333-8444-555555555555"
        status = b"true"
        found = json.dumps({"node_started": 1.0, "label": "Bricklet"}).encode()
        factory = FakeClientFactory(
            {
                "messages": [
                    message(f"nodes/{node}/online", status),
                    message(f"nodes/{node}/hosts/{host}/devices/{host}/info", found),
                    message(f"nodes/{node}/hosts/{host}/devices/x/info", found),
                ],
                "error": aiomqtt.MqttError("Disconnected during message iteration"),
            },
            {"messages": [message(f"nodes/{node}/online", status)], "hang": True},
        )
        listener = self.make_listener(factory)
        with self.assertLogs("realtime.mqtt", level="DEBUG"):
            listener.handle_message(f"nodes/{node}/hosts/{host}/devices/{host}/info", found)
            task = listener.start()
            await wait_until(lambda: len(factory.clients) == 2 and listener.presence.nodes())
            self.assertIs(listener.start(), task)
        self.assertEqual(listener.presence.devices(), [])  # Cleared on reconnect, the device was not sent again
        self.assertEqual(listener.messages_invalid, 1)
        self.assertEqual(self.hub.channels(), [])
        await listener.stop()

    def test_status_changes(self):
        """Changes of the state, the broker and the last error are reported to the status stream, others are not."""
        changes: list[str] = []
        events.add_listener(changes.append)
        self.addCleanup(events.remove_listener, changes.append)
        listener = self.make_listener(FakeClientFactory())
        changes.clear()
        listener.state = ListenerState.CONNECTING
        listener.state = ListenerState.CONNECTING
        listener.broker = ("broker1", 1883)
        listener.last_error = "boom"
        listener.messages_received = 5
        self.assertEqual(changes, ["status"] * 3)
        changes.clear()
        listener.handle_message(f"nodes/{UUID}/online", b"true")
        listener.handle_message("sensors/a", payload())
        self.assertEqual(changes, ["devices", "channels"])

    def test_subscriptions(self):
        """The presence topics are only added if the configured filters do not cover them."""
        listener = self.make_listener(FakeClientFactory())
        self.assertEqual(listener.subscriptions, ["sensors/#", "other/+", "nodes/#"])
        listener.topics = ["#"]
        self.assertEqual(listener.subscriptions, ["#"])
        listener.topics = ["nodes/#"]
        self.assertEqual(listener.subscriptions, ["nodes/#"])

    async def test_stop_finished_task(self):
        """Stopping a listener whose task has already finished."""
        listener = self.make_listener(FakeClientFactory())
        with mock.patch.object(listener, "run", mock.AsyncMock()):
            task = listener.start()
            await task
        self.assertFalse(listener.running)
        await listener.stop()
        self.assertEqual(listener.state, ListenerState.STOPPED)

    def test_hostile_message_is_dropped(self):
        """A message the parsers cannot handle is dropped like an invalid one: it must not end the connection."""
        listener = self.make_listener(FakeClientFactory())
        hostile = [
            ("sensors/a", payload(timestamp=10**400)),
            ("sensors/a", b"[" * 200_000),
            (f"nodes/{UUID}/info", json.dumps({"label": "Lab 1", "started": 10**400}).encode()),
            (f"nodes/{UUID}/logs/error", b"[" * 200_000),
        ]
        with self.assertLogs("realtime.mqtt", level="WARNING"):
            for topic, data in hostile:
                listener.handle_message(topic, data)
        self.assertEqual(listener.messages_invalid, len(hostile))
        # Also an error nobody thought of, here of the presence registry
        with (
            mock.patch.object(listener.presence, "handle", side_effect=RuntimeError("boom")),
            self.assertLogs("realtime.mqtt", level="DEBUG") as logs,
        ):
            listener.handle_message(f"nodes/{UUID}/online", b"true")
        self.assertIn("RuntimeError: boom", logs.output[0])
        self.assertEqual(listener.messages_invalid, len(hostile) + 1)
        self.assertEqual(listener.hub.channel_count, 0)

    def test_invalid_payload_rate_limit(self):
        """Invalid payloads are logged as a warning at most once per interval."""
        listener = self.make_listener(FakeClientFactory())
        with self.assertLogs("realtime.mqtt", level="WARNING") as logs:
            listener.handle_message("a", b"x")
            listener.handle_message("a", b"y")
            listener.handle_message("a", b"z")
            listener._last_invalid_warning -= mqtt.INVALID_PAYLOAD_LOG_INTERVAL  # pylint: disable=protected-access
            listener.handle_message("b", b"w")
        self.assertEqual(len(logs.output), 2)
        self.assertIn("Dropped 1 invalid", logs.output[0])
        self.assertIn("Dropped 3 invalid", logs.output[1])
        self.assertEqual(listener.messages_invalid, 4)

    def test_invalid_payload_topic_is_escaped(self):
        """The topic is chosen by whoever publishes: a line break in it must not start a line of its own in the log."""
        listener = self.make_listener(FakeClientFactory())
        with self.assertLogs("realtime.mqtt", level="DEBUG") as logs:
            listener.handle_message("a\n2026-12-18 10:00:00.000 INFO:     service: admin changed log_level", b"x")
        self.assertEqual(len(logs.output), 2)
        for line in logs.output:
            self.assertNotIn("\n", line)
            self.assertIn("on topic 'a\\n2026-12-18 10:00:00.000 INFO:     service: admin changed log_level'", line)


class EnsureListenerTests(SimpleTestCase):
    """Starting the process-wide listener lazily."""

    databases = {"default"}  # The effective settings read the settings page

    def setUp(self):
        isolate_settings(self)
        reset_hub()

    def tearDown(self):
        reset_hub()

    @override_settings(KRAKEN_MQTT=MQTT_SETTINGS)
    async def test_started_once(self):
        """The listener is started once per event loop and restarted if it died or belongs to another loop."""
        factory = FakeClientFactory()
        self.assertEqual(get_listener_status()["state"], "stopped")
        self.assertIsNone(get_presence())
        try:
            with mock.patch("aiomqtt.Client", factory):
                listener = ensure_listener_started()
                assert listener is not None
                self.assertIs(ensure_listener_started(), listener)
                self.assertIs(get_presence(), listener.presence)
                self.assertIs(listener.hub, get_hub())
                with self.assertLogs("realtime.mqtt", "INFO") as logs:
                    await wait_until(lambda: listener.state == ListenerState.CONNECTED)
                topics = ", ".join(listener.subscriptions)
                self.assertIn(
                    f"INFO:realtime.mqtt:The MQTT broker is connected and subscribed to {topics} (broker1:1883).",
                    logs.output,
                )
                self.assertEqual(get_listener_status()["broker"], "broker1:1883")
                self.assertEqual(factory.clients[0].kwargs["password"], "secret")

                # A listener started on another event loop is replaced
                mqtt._service._loop = mock.Mock()  # pylint: disable=protected-access
                replacement = ensure_listener_started()
                assert replacement is not None
                self.assertIsNot(replacement, listener)
                await listener.stop()

                # A listener whose task has ended is replaced
                await replacement.stop()
                self.assertIsNot(ensure_listener_started(), replacement)
        finally:
            await stop_listener()
        self.assertEqual(get_listener_status()["state"], "stopped")

    @override_settings(KRAKEN_MQTT=MQTT_SETTINGS)
    async def test_replacement_reported(self):
        """Starting and stopping the listener of the process changes its status, presence and logs."""
        changes: list[str] = []
        events.add_listener(changes.append)
        self.addCleanup(events.remove_listener, changes.append)
        try:
            with mock.patch("aiomqtt.Client", FakeClientFactory()):
                ensure_listener_started()
                self.assertEqual(changes[-3:], ["status", "devices", "logs"])
                changes.clear()
                ensure_listener_started()  # Running: no change
                self.assertEqual(changes, [])
        finally:
            await stop_listener()
        self.assertEqual(changes[-3:], ["status", "devices", "logs"])

    @override_settings(KRAKEN_MQTT=MQTT_SETTINGS | {"hosts": "bad host"})
    async def test_misconfigured(self):
        """An invalid configuration disables the listener and is reported in the status."""
        with self.assertLogs("realtime.mqtt", level="ERROR"):
            self.assertIsNone(ensure_listener_started())
        self.assertIsNone(ensure_listener_started())
        status = get_listener_status()
        self.assertEqual(status["state"], "misconfigured")
        self.assertIn("bad host", status["last_error"])
        await stop_listener()
        self.assertEqual(get_listener_status()["state"], "stopped")

    @override_settings(KRAKEN_MQTT=MQTT_SETTINGS)
    async def test_restart(self):
        """A restart replaces a running or misconfigured listener and does not start one that never ran."""
        factory = FakeClientFactory()
        try:
            with mock.patch("aiomqtt.Client", factory):
                self.assertIsNone(await restart_listener())  # Never started
                self.assertEqual(get_listener_status()["state"], "stopped")

                listener = ensure_listener_started()
                assert listener is not None
                await wait_until(lambda: listener.state == ListenerState.CONNECTED)
                with override_settings(KRAKEN_MQTT=MQTT_SETTINGS | {"hosts": "broker3:1885"}):
                    replacement = await restart_listener()
                self.assertIsNot(replacement, listener)
                assert replacement is not None
                self.assertFalse(listener.running)
                await wait_until(lambda: replacement.state == ListenerState.CONNECTED)
                self.assertEqual(get_listener_status()["broker"], "broker3:1885")

                # An invalid configuration disables the listener, a restart retries with the current settings
                with override_settings(KRAKEN_MQTT=MQTT_SETTINGS | {"hosts": "bad host"}):
                    with self.assertLogs("realtime.mqtt", level="ERROR"):
                        self.assertIsNone(await restart_listener())
                self.assertEqual(get_listener_status()["state"], "misconfigured")
                self.assertIsNotNone(await restart_listener())
        finally:
            await stop_listener()
