"""Tests of the topology graph builder."""

import json
import random

from django.test import SimpleTestCase

from topology.graph import ANY_NODE_ID, build_graph

NODE_A = "11111111-1111-1111-1111-111111111111"
NODE_B = "22222222-2222-2222-2222-222222222222"
HOST_TF = "aaaaaaaa-0000-0000-0000-000000000001"
HOST_GPIB = "aaaaaaaa-0000-0000-0000-000000000002"
HOST_LN = "aaaaaaaa-0000-0000-0000-000000000003"
HOST_V6 = "aaaaaaaa-0000-0000-0000-000000000004"
HOST_SAD = "aaaaaaaa-0000-0000-0000-000000000005"
SENSOR_DMM = "bbbbbbbb-0000-0000-0000-000000000001"
SENSOR_TF = "cccccccc-0000-0000-0000-000000000001"
SENSOR_LN = "dddddddd-0000-0000-0000-000000000001"


def host(doc_id, driver="generic_ethernet", **kwargs):
    """Create a SensorHost document."""
    doc = {
        "id": doc_id,
        "label": f"Host {doc_id[-1]}",
        "description": "",
        "enabled": True,
        "hostname": "192.168.1.1",
        "port": 4223,
        "board": None,
        "pad": None,
        "sad": 0,
        "driver": driver,
        "node_id": None,
        "reconnect_interval": 3,
    }
    doc.update(kwargs)
    return doc


def generic(doc_id, host_id, topic="sensors/dmm/voltage", **kwargs):
    """Create a generic sensor document with one channel, sid 0."""
    doc = {
        "id": doc_id,
        "type": "generic",
        "label": "DMM",
        "enabled": True,
        "host": host_id,
        "driver": "generic_scpi",
        "interval": 1.0,
        "channels": [{"sid": 0, "topic": topic, "unit": "V"}],
        "on_read": {"function": "read", "timeout": 1},
    }
    doc.update(kwargs)
    return doc


def uid_sensor(doc_id, uid, channels, **kwargs):
    """Create a Tinkerforge or LabNode sensor document. `channels` are its channels by sid."""
    doc = {"id": doc_id, "label": f"Stack {uid}", "enabled": True, "uid": uid}
    if isinstance(channels, dict):
        channels = [{"sid": int(sid)} | entry if isinstance(entry, dict) else entry for sid, entry in channels.items()]
    doc["channels"] = channels
    doc.update(kwargs)
    return doc


def channel(topic, interval=1, unit="°C"):
    """Create a channel of a Tinkerforge or LabNode sensor, without its sid."""
    return {"interval": interval, "topic": topic, "unit": unit, "description": f"{topic} description"}


class GraphTestCase(SimpleTestCase):
    """Helpers to look up nodes and edges."""

    @staticmethod
    def nodes(graph):
        """Return the nodes by id."""
        return {node["id"]: node for node in graph["nodes"]}

    @staticmethod
    def edges(graph):
        """Return the edges as (source, target, kind) tuples."""
        return {(edge["source"], edge["target"], edge["kind"]) for edge in graph["edges"]}


class EmptyGraphTests(GraphTestCase):
    """An empty database."""

    def test_empty(self):
        """Only the virtual root is present."""
        graph = build_graph([], [], [], [])
        self.assertEqual(
            graph["nodes"],
            [
                {
                    "id": ANY_NODE_ID,
                    "kind": "kraken",
                    "label": "Any node (unassigned)",
                    "enabled": True,
                    "invalid": False,
                    "flags": [],
                    "data": {"node_id": None, "virtual": True},
                    "ref": None,
                }
            ],
        )
        self.assertEqual(graph["edges"], [])
        self.assertEqual(
            graph["stats"],
            {
                "kraken_nodes": 0,
                "hosts": 0,
                "sensors": 0,
                "channels": 0,
                "disabled": 0,
                "invalid": 0,
                "orphans": 0,
                "conflicts": 0,
                "nodes": 1,
                "edges": 0,
            },
        )


class FullGraphTests(GraphTestCase):
    """A typical setup with all kinds of nodes."""

    def setUp(self):
        self.hosts = [
            host(HOST_TF, "tinkerforge", node_id=NODE_A),
            host(HOST_GPIB, "prologix_gpib", node_id="00000000-0000-0000-0000-000000000000", pad=22, sad=96),
            host(HOST_LN, "labnode", node_id=NODE_B.upper()),
        ]
        self.generic = [generic(SENSOR_DMM, HOST_GPIB.upper())]
        self.tinkerforge = [uid_sensor(SENSOR_TF, 42, {"0": channel("sensors/tf/temp"), "1": channel("sensors/tf/rh")})]
        self.labnode = [uid_sensor(SENSOR_LN, 7, {"0": channel("sensors/ln/temp", interval=1000)})]

    def build(self):
        """Build the graph of the setup."""
        return build_graph(self.hosts, self.generic, self.tinkerforge, self.labnode)

    def test_nodes(self):
        """All nodes are created with the expected kinds and are in a stable order."""
        graph = self.build()
        self.assertEqual(
            [node["id"] for node in graph["nodes"]],
            [
                ANY_NODE_ID,
                f"kraken:{NODE_A}",
                f"kraken:{NODE_B}",
                f"host:{HOST_TF}",
                f"host:{HOST_GPIB}",
                f"host:{HOST_LN}",
                "discovery:labnode",
                "discovery:tinkerforge",
                "sensor:generic:" + SENSOR_DMM,
                "sensor:labnode:" + SENSOR_LN,  # "Stack 7" < "Stack 42"
                "sensor:tinkerforge:" + SENSOR_TF,
                "channel:sensors/dmm/voltage",
                "channel:sensors/ln/temp",
                "channel:sensors/tf/rh",
                "channel:sensors/tf/temp",
            ],
        )
        self.assertTrue(all(node["enabled"] and not node["invalid"] and not node["flags"] for node in graph["nodes"]))
        json.dumps(graph)  # JSON-safe

    def test_edges(self):
        """All relations are present and sorted by id."""
        graph = self.build()
        self.assertEqual(
            self.edges(graph),
            {
                (f"kraken:{NODE_A}", f"host:{HOST_TF}", "serves"),
                (ANY_NODE_ID, f"host:{HOST_GPIB}", "serves"),
                (f"kraken:{NODE_B}", f"host:{HOST_LN}", "serves"),
                (f"host:{HOST_GPIB}", f"sensor:generic:{SENSOR_DMM}", "connects"),
                (f"host:{HOST_TF}", "discovery:tinkerforge", "may_discover"),
                (f"host:{HOST_LN}", "discovery:labnode", "may_discover"),
                ("discovery:tinkerforge", f"sensor:tinkerforge:{SENSOR_TF}", "contains"),
                ("discovery:labnode", f"sensor:labnode:{SENSOR_LN}", "contains"),
                (f"sensor:generic:{SENSOR_DMM}", "channel:sensors/dmm/voltage", "publishes"),
                (f"sensor:tinkerforge:{SENSOR_TF}", "channel:sensors/tf/temp", "publishes"),
                (f"sensor:tinkerforge:{SENSOR_TF}", "channel:sensors/tf/rh", "publishes"),
                (f"sensor:labnode:{SENSOR_LN}", "channel:sensors/ln/temp", "publishes"),
            },
        )
        ids = [edge["id"] for edge in graph["edges"]]
        self.assertEqual(ids, sorted(ids))
        edge = next(edge for edge in graph["edges"] if edge["kind"] == "serves" and edge["source"] == ANY_NODE_ID)
        self.assertEqual(edge["id"], f"serves:{ANY_NODE_ID}->host:{HOST_GPIB}")

    def test_node_details(self):
        """The nodes carry the details needed by the frontend."""
        nodes = self.nodes(self.build())
        self.assertEqual(nodes[f"kraken:{NODE_B}"]["data"], {"node_id": NODE_B, "virtual": False})
        self.assertEqual(nodes[f"kraken:{NODE_B}"]["label"], f"Kraken {NODE_B}")
        gpib = nodes[f"host:{HOST_GPIB}"]
        self.assertEqual(gpib["ref"], {"collection": "hosts", "id": HOST_GPIB})
        self.assertEqual(gpib["label"], "Host 2")
        self.assertEqual(
            gpib["data"],
            {
                "hostname": "192.168.1.1",
                "port": 4223,
                "board": None,
                "pad": 22,
                "sad": 96,
                "driver": "prologix_gpib",
                "node_id": "00000000-0000-0000-0000-000000000000",
                "description": "",
                "reconnect_interval": 3,
                "self_enabled": True,
            },
        )
        dmm = nodes[f"sensor:generic:{SENSOR_DMM}"]
        self.assertEqual(dmm["ref"], {"collection": "generic-sensors", "id": SENSOR_DMM})
        self.assertEqual(
            dmm["data"],
            {
                "subkind": "generic",
                "self_enabled": True,
                "description": None,
                "driver": "generic_scpi",
                "host": HOST_GPIB,
                "interval": 1.0,
                "channels": 1,
            },
        )
        stack = nodes[f"sensor:tinkerforge:{SENSOR_TF}"]
        self.assertEqual(stack["ref"], {"collection": "tinkerforge-sensors", "id": SENSOR_TF})
        self.assertEqual(stack["data"]["uid"], 42)
        self.assertEqual(stack["data"]["channels"], 2)
        self.assertEqual(stack["data"]["subkind"], "tinkerforge")
        self.assertEqual(nodes[f"sensor:labnode:{SENSOR_LN}"]["ref"]["collection"], "labnode-sensors")
        group = nodes["discovery:tinkerforge"]
        self.assertEqual(group["label"], "Tinkerforge devices — matched by UID at runtime")
        self.assertEqual(group["data"], {"driver": "tinkerforge", "collection": "tinkerforge-sensors", "hosts": 1})
        self.assertIsNone(group["ref"])

    def test_channel_details(self):
        """Channels describe the topic and their publisher."""
        nodes = self.nodes(self.build())
        temp = nodes["channel:sensors/tf/temp"]
        self.assertEqual(temp["label"], "sensors/tf/temp")
        self.assertIsNone(temp["ref"])
        self.assertEqual(
            temp["data"],
            {
                "topic": "sensors/tf/temp",
                "unit": "°C",
                "sid": "0",
                "interval": 1,
                "sensor": SENSOR_TF,
                "description": "sensors/tf/temp description",
                "publishers": [
                    {
                        "sensor": SENSOR_TF,
                        "node": f"sensor:tinkerforge:{SENSOR_TF}",
                        "sid": "0",
                        "interval": 1,
                        "unit": "°C",
                    }
                ],
            },
        )
        voltage = nodes["channel:sensors/dmm/voltage"]["data"]
        # A channel of a generic sensor has the interval of its sensor
        self.assertEqual(voltage["sid"], "0")
        self.assertEqual((voltage["unit"], voltage["interval"], voltage["sensor"]), ("V", 1.0, SENSOR_DMM))

    def test_stats(self):
        """The statistics summarize the graph."""
        self.assertEqual(
            self.build()["stats"],
            {
                "kraken_nodes": 2,
                "hosts": 3,
                "sensors": 3,
                "channels": 4,
                "disabled": 0,
                "invalid": 0,
                "orphans": 0,
                "conflicts": 0,
                "nodes": 15,
                "edges": 12,
            },
        )

    def test_daemon_tinkerforge_driver_name(self):
        """The daemon names its Tinkerforge host driver "tinkerforge2"; such hosts discover Tinkerforge sensors."""
        self.hosts[0] = host(HOST_TF, "tinkerforge2", node_id=NODE_A)
        graph = self.build()
        edges = {(edge["source"], edge["target"], edge["kind"]) for edge in graph["edges"]}
        self.assertIn((f"host:{HOST_TF}", "discovery:tinkerforge", "may_discover"), edges)
        group = next(node for node in graph["nodes"] if node["id"] == "discovery:tinkerforge")
        self.assertNotIn("no_hosts", group["flags"])

    def test_deterministic(self):
        """The result does not depend on the order of the input."""
        expected = self.build()
        self.hosts.append(host("aaaaaaaa-0000-0000-0000-000000000004", node_id=NODE_A, label="another"))
        self.generic.append(generic("bbbbbbbb-0000-0000-0000-000000000002", HOST_TF, topic="sensors/x"))
        expected = self.build()
        rng = random.Random(0)
        for _ in range(5):
            for items in (self.hosts, self.generic, self.tinkerforge, self.labnode):
                rng.shuffle(items)
            self.assertEqual(self.build(), expected)

    def test_unassigned_node_ids(self):
        """Hosts without node id, an empty or the zero node id are served by any node."""
        hosts = [
            host(HOST_TF, node_id=None),
            host(HOST_GPIB, node_id=""),
            host(HOST_LN),
        ]
        del hosts[2]["node_id"]
        graph = build_graph(hosts, [], [], [])
        self.assertEqual([node["id"] for node in graph["nodes"] if node["kind"] == "kraken"], [ANY_NODE_ID])
        self.assertEqual({edge["source"] for edge in graph["edges"]}, {ANY_NODE_ID})
        self.assertEqual(graph["stats"]["kraken_nodes"], 0)

    def test_shared_kraken_node(self):
        """Hosts sharing a node id share one Kraken node."""
        graph = build_graph([host(HOST_TF, node_id=NODE_A), host(HOST_GPIB, node_id=NODE_A.upper())], [], [], [])
        self.assertEqual(graph["stats"]["kraken_nodes"], 1)
        self.assertEqual(
            self.edges(graph),
            {(f"kraken:{NODE_A}", f"host:{HOST_TF}", "serves"), (f"kraken:{NODE_A}", f"host:{HOST_GPIB}", "serves")},
        )


class LabelTests(GraphTestCase):
    """Fallback labels for entries without a label."""

    def test_fallback_labels(self):
        """Hosts fall back to their address or the id, sensors to the uid or the id."""
        hosts = [
            host(HOST_TF, label=None, hostname="tf.lab", port=4223),
            host(HOST_GPIB, label="", hostname=None),
            host(HOST_V6, label=None, hostname="2001:db8::1", port=5025),
            host(HOST_LN, "linux-gpib", label=None, hostname=None, port=None, board=0, pad=5),
            host(HOST_SAD, "linux-gpib", label=None, hostname=None, port=None, board=0, pad=5, sad=96),
        ]
        generic_sensors = [generic(SENSOR_DMM, HOST_GPIB, label=None)]
        tinkerforge = [uid_sensor(SENSOR_TF, 42, {}, label="")]
        labnode = [uid_sensor(SENSOR_LN, None, {}, label=None)]
        nodes = self.nodes(build_graph(hosts, generic_sensors, tinkerforge, labnode))
        self.assertEqual(nodes[f"host:{HOST_TF}"]["label"], "tf.lab:4223")
        self.assertEqual(nodes[f"host:{HOST_V6}"]["label"], "[2001:db8::1]:5025")  # The port can be told from it
        self.assertEqual(nodes[f"host:{HOST_LN}"]["label"], "board 0 · pad 5")
        self.assertEqual(nodes[f"host:{HOST_SAD}"]["label"], "board 0 · pad 5 · sad 96")
        self.assertEqual(nodes[f"host:{HOST_GPIB}"]["label"], HOST_GPIB)
        self.assertEqual(nodes[f"sensor:generic:{SENSOR_DMM}"]["label"], SENSOR_DMM)
        self.assertEqual(nodes[f"sensor:tinkerforge:{SENSOR_TF}"]["label"], SENSOR_TF)
        self.assertEqual(nodes[f"sensor:labnode:{SENSOR_LN}"]["label"], SENSOR_LN)


class OrderTests(GraphTestCase):
    """Nodes of a kind are sorted by label in natural order, then by id."""

    @staticmethod
    def sensor_labels(labels):
        """Build a graph of generic sensors with these labels and ids in reverse order, return the sorted labels."""
        hosts = [host(HOST_GPIB)]
        sensors = [
            generic(f"bbbbbbbb-0000-0000-0000-{len(labels) - index:012d}", HOST_GPIB, label=label, topic=f"t/{index}")
            for index, label in enumerate(labels)
        ]
        graph = build_graph(hosts, sensors, [], [])
        return [node["label"] for node in graph["nodes"] if node["kind"] == "sensor"]

    def test_numbers(self):
        """Numbers are compared by their value."""
        labels = [f"West PID {number}" for number in range(14)]
        self.assertEqual(self.sensor_labels(list(reversed(labels))), labels)
        self.assertEqual(self.sensor_labels(["DMM 100", "DMM 20", "DMM 3"]), ["DMM 3", "DMM 20", "DMM 100"])

    def test_case(self):
        """The case does not matter."""
        self.assertEqual(self.sensor_labels(["b", "A", "a 2", "C", "B 1"]), ["A", "a 2", "b", "B 1", "C"])

    def test_leading_and_trailing_numbers(self):
        """Numbers at the start or the end of a label, several numbers and a number before text."""
        self.assertEqual(
            self.sensor_labels(["10 kV", "2 kV", "kV", "Rack 1 slot 10", "Rack 1 slot 9", "Rack 10", "Rack 1"]),
            ["2 kV", "10 kV", "kV", "Rack 1", "Rack 1 slot 9", "Rack 1 slot 10", "Rack 10"],
        )

    def test_equal_labels(self):
        """Labels that only differ in case or leading zeros fall back to the id."""
        hosts = [host(HOST_GPIB)]
        sensors = [
            generic("bbbbbbbb-0000-0000-0000-000000000003", HOST_GPIB, label="PID 2", topic="t/3"),
            generic("bbbbbbbb-0000-0000-0000-000000000001", HOST_GPIB, label="pid 02", topic="t/1"),
            generic("bbbbbbbb-0000-0000-0000-000000000002", HOST_GPIB, label="Pid 2", topic="t/2"),
        ]
        graph = build_graph(hosts, sensors, [], [])
        self.assertEqual(
            [node["id"] for node in graph["nodes"] if node["kind"] == "sensor"],
            [f"sensor:generic:bbbbbbbb-0000-0000-0000-00000000000{number}" for number in (1, 2, 3)],
        )

    def test_channels(self):
        """Channels are sorted by topic in natural order as well."""
        hosts = [host(HOST_GPIB)]
        sensors = [
            generic(f"bbbbbbbb-0000-0000-0000-{number:012d}", HOST_GPIB, topic=f"sensors/west/pid{number}")
            for number in (10, 2, 1)
        ]
        graph = build_graph(hosts, sensors, [], [])
        self.assertEqual(
            [node["label"] for node in graph["nodes"] if node["kind"] == "channel"],
            ["sensors/west/pid1", "sensors/west/pid2", "sensors/west/pid10"],
        )


class EnabledTests(GraphTestCase):
    """Disabled entries and how they propagate."""

    def test_disabled_host_propagates(self):
        """Sensors on a disabled host and their channels are effectively disabled."""
        graph = build_graph([host(HOST_GPIB, enabled=False)], [generic(SENSOR_DMM, HOST_GPIB)], [], [])
        nodes = self.nodes(graph)
        self.assertFalse(nodes[f"host:{HOST_GPIB}"]["enabled"])
        self.assertEqual(nodes[f"host:{HOST_GPIB}"]["flags"], ["disabled"])
        self.assertFalse(nodes[f"host:{HOST_GPIB}"]["data"]["self_enabled"])
        sensor = nodes[f"sensor:generic:{SENSOR_DMM}"]
        self.assertFalse(sensor["enabled"])
        self.assertTrue(sensor["data"]["self_enabled"])
        self.assertEqual(sensor["flags"], [])
        self.assertFalse(nodes["channel:sensors/dmm/voltage"]["enabled"])
        self.assertTrue(nodes[ANY_NODE_ID]["enabled"])
        self.assertEqual(graph["stats"]["disabled"], 3)

    def test_disabled_sensor(self):
        """A disabled sensor is flagged, its host is not affected."""
        nodes = self.nodes(build_graph([host(HOST_GPIB)], [generic(SENSOR_DMM, HOST_GPIB, enabled=False)], [], []))
        self.assertTrue(nodes[f"host:{HOST_GPIB}"]["enabled"])
        self.assertFalse(nodes[f"sensor:generic:{SENSOR_DMM}"]["enabled"])
        self.assertEqual(nodes[f"sensor:generic:{SENSOR_DMM}"]["flags"], ["disabled"])
        self.assertFalse(nodes["channel:sensors/dmm/voltage"]["enabled"])

    def test_missing_enabled_defaults_to_true(self):
        """Documents without an enabled key are enabled, like in the daemon."""
        doc = host(HOST_GPIB)
        del doc["enabled"]
        self.assertTrue(self.nodes(build_graph([doc], [], [], []))[f"host:{HOST_GPIB}"]["enabled"])

    def test_discovery_needs_enabled_host(self):
        """Discovered sensors are only enabled if at least one host of their driver is enabled."""
        sensors = [uid_sensor(SENSOR_TF, 42, {"0": channel("sensors/tf/temp")})]
        hosts = [host(HOST_TF, "tinkerforge", enabled=False), host(HOST_LN, "tinkerforge", enabled=False)]
        nodes = self.nodes(build_graph(hosts, [], sensors, []))
        self.assertFalse(nodes["discovery:tinkerforge"]["enabled"])
        self.assertFalse(nodes[f"sensor:tinkerforge:{SENSOR_TF}"]["enabled"])
        self.assertFalse(nodes["channel:sensors/tf/temp"]["enabled"])
        hosts[1]["enabled"] = True
        nodes = self.nodes(build_graph(hosts, [], sensors, []))
        self.assertTrue(nodes["discovery:tinkerforge"]["enabled"])
        self.assertTrue(nodes[f"sensor:tinkerforge:{SENSOR_TF}"]["enabled"])
        self.assertEqual(nodes["discovery:tinkerforge"]["data"]["hosts"], 2)

    def test_channel_enabled_if_any_publisher_is(self):
        """A shared topic is live as long as one publisher is enabled."""
        sensors = [
            generic(SENSOR_DMM, HOST_GPIB, enabled=False),
            generic("bbbbbbbb-0000-0000-0000-000000000002", HOST_GPIB),
        ]
        nodes = self.nodes(build_graph([host(HOST_GPIB)], sensors, [], []))
        self.assertTrue(nodes["channel:sensors/dmm/voltage"]["enabled"])


class DiscoveryTests(GraphTestCase):
    """Discovery groups of the runtime-matched drivers."""

    def test_no_group_without_hosts_and_sensors(self):
        """Groups are only created if a driver is in use."""
        graph = build_graph([host(HOST_GPIB)], [], [], [])
        self.assertFalse([node for node in graph["nodes"] if node["kind"] == "discovery"])

    def test_host_with_an_invalid_driver(self):
        """A host whose driver is no text, e.g. a list written with mongosh, is shown, but discovers nothing."""
        for driver in (["tinkerforge"], {"name": "labnode"}, 5, None):
            with self.subTest(driver=driver):
                invalid = host(HOST_GPIB, driver, _invalid=[{"loc": ["driver"], "msg": "Input should be a string"}])
                graph = build_graph([invalid, host(HOST_LN, "labnode")], [], [], [])
                nodes = self.nodes(graph)
                self.assertEqual(nodes[f"host:{HOST_GPIB}"]["data"]["driver"], driver)
                self.assertEqual(nodes["discovery:labnode"]["data"]["hosts"], 1)
                self.assertNotIn("discovery:tinkerforge", nodes)

    def test_group_without_sensors(self):
        """A host of the driver creates a group even if no sensors are configured."""
        graph = build_graph([host(HOST_LN, "labnode")], [], [], [])
        nodes = self.nodes(graph)
        self.assertEqual(nodes["discovery:labnode"]["flags"], [])
        self.assertEqual(
            self.edges(graph) - {(ANY_NODE_ID, f"host:{HOST_LN}", "serves")},
            {(f"host:{HOST_LN}", "discovery:labnode", "may_discover")},
        )

    def test_group_without_hosts(self):
        """Sensors that no host can discover are flagged."""
        nodes = self.nodes(build_graph([], [], [], [uid_sensor(SENSOR_LN, 7, {"0": channel("sensors/ln/temp")})]))
        group = nodes["discovery:labnode"]
        self.assertEqual(group["flags"], ["no_hosts"])
        self.assertFalse(group["enabled"])
        self.assertEqual(group["data"]["hosts"], 0)
        self.assertFalse(nodes[f"sensor:labnode:{SENSOR_LN}"]["enabled"])


class OrphanTests(GraphTestCase):
    """Generic sensors referencing a host that does not exist."""

    def test_orphans(self):
        """Dangling and missing host references are attached to the orphans node."""
        sensors = [
            generic(SENSOR_DMM, "eeeeeeee-0000-0000-0000-000000000000", topic="sensors/a"),
            generic("bbbbbbbb-0000-0000-0000-000000000002", None, topic="sensors/b"),
            generic("bbbbbbbb-0000-0000-0000-000000000003", "not-a-uuid", topic="sensors/c"),
        ]
        graph = build_graph([host(HOST_GPIB)], sensors, [], [])
        nodes = self.nodes(graph)
        orphans = nodes["orphans"]
        self.assertEqual((orphans["kind"], orphans["label"], orphans["enabled"]), ("orphans", "Missing host", False))
        self.assertIsNone(orphans["ref"])
        for sensor in sensors:
            node = nodes[f"sensor:generic:{sensor['id']}"]
            self.assertEqual(node["flags"], ["orphan"])
            self.assertFalse(node["enabled"])
            self.assertIn(("orphans", node["id"], "connects"), self.edges(graph))
        self.assertEqual(nodes[f"sensor:generic:{SENSOR_DMM}"]["data"]["host"], "eeeeeeee-0000-0000-0000-000000000000")
        self.assertEqual(nodes["sensor:generic:bbbbbbbb-0000-0000-0000-000000000003"]["data"]["host"], "not-a-uuid")
        self.assertEqual(graph["stats"]["orphans"], 3)
        self.assertEqual(graph["stats"]["disabled"], 6)  # 3 sensors + 3 channels

    def test_no_orphans_node_if_not_needed(self):
        """The orphans node is only present if there are orphans."""
        self.assertNotIn(
            "orphans", self.nodes(build_graph([host(HOST_GPIB)], [generic(SENSOR_DMM, HOST_GPIB)], [], []))
        )


class ConflictTests(GraphTestCase):
    """Several sensors publishing the same topic."""

    def test_duplicate_topic(self):
        """One channel node with an edge from each publisher, flagged as conflict."""
        topic = "sensors/shared"
        generic_sensors = [generic(SENSOR_DMM, HOST_GPIB, topic=topic, unit="V")]
        tinkerforge = [uid_sensor(SENSOR_TF, 42, {"3": channel(topic)})]
        graph = build_graph([host(HOST_GPIB)], generic_sensors, tinkerforge, [])
        nodes = self.nodes(graph)
        shared = nodes[f"channel:{topic}"]
        self.assertEqual(shared["flags"], ["conflict"])
        self.assertEqual(
            [(publisher["node"], publisher["sid"]) for publisher in shared["data"]["publishers"]],
            [(f"sensor:generic:{SENSOR_DMM}", "0"), (f"sensor:tinkerforge:{SENSOR_TF}", "3")],
        )
        self.assertEqual(shared["data"]["sensor"], SENSOR_DMM)
        self.assertIn((f"sensor:generic:{SENSOR_DMM}", f"channel:{topic}", "publishes"), self.edges(graph))
        self.assertIn((f"sensor:tinkerforge:{SENSOR_TF}", f"channel:{topic}", "publishes"), self.edges(graph))
        self.assertEqual(graph["stats"]["conflicts"], 1)
        self.assertEqual(graph["stats"]["channels"], 1)

    def test_duplicate_topic_within_one_sensor(self):
        """Two sids of one device publishing the same topic are a conflict, but there is only one edge."""
        tinkerforge = [uid_sensor(SENSOR_TF, 42, {"1": channel("sensors/t"), "0": channel("sensors/t")})]
        graph = build_graph([], [], tinkerforge, [])
        shared = self.nodes(graph)["channel:sensors/t"]
        self.assertEqual(shared["flags"], ["conflict"])
        self.assertEqual([publisher["sid"] for publisher in shared["data"]["publishers"]], ["0", "1"])
        self.assertEqual(sum(1 for edge in graph["edges"] if edge["kind"] == "publishes"), 1)

    def test_publishers_in_natural_order(self):
        """
        The publishers are in natural order of their sensor labels and sids: numbers by their value, case-insensitively,
        ties by the label; the first one describes the channel.
        """
        topic = "sensors/shared"
        sensors = {"bbbbbbbb-0000-0000-0000-00000000000a": "PID 10", "bbbbbbbb-0000-0000-0000-00000000000b": "pid 2"}
        sensors[SENSOR_DMM] = "PID 2"
        generic_sensors = [generic(doc_id, HOST_GPIB, topic=topic, label=label) for doc_id, label in sensors.items()]
        tinkerforge = [uid_sensor(SENSOR_TF, 42, {"10": channel(topic), "2": channel(topic)})]
        shared = self.nodes(build_graph([host(HOST_GPIB)], generic_sensors, tinkerforge, []))[f"channel:{topic}"]
        self.assertEqual(
            [(publisher["sensor"], publisher["sid"]) for publisher in shared["data"]["publishers"]],
            [
                (SENSOR_DMM, "0"),
                ("bbbbbbbb-0000-0000-0000-00000000000b", "0"),
                ("bbbbbbbb-0000-0000-0000-00000000000a", "0"),
                (SENSOR_TF, "2"),
                (SENSOR_TF, "10"),
            ],
        )
        self.assertEqual(shared["data"]["sensor"], SENSOR_DMM)


class InvalidDocumentTests(GraphTestCase):
    """Documents that failed validation are shown and flagged."""

    def test_invalid_documents(self):
        """Malformed fields do not break the graph."""
        errors = [{"loc": ["port"], "msg": "Input should be a valid integer"}]
        hosts = [host(HOST_GPIB, node_id="node-42", port="abc", _invalid=errors), host(HOST_TF, _invalid=[])]
        generic_sensors = [generic(SENSOR_DMM, HOST_GPIB, topic=None, _invalid=True)]
        tinkerforge = [
            uid_sensor(SENSOR_TF, "x", {"0": "garbage", "1": {"topic": ""}, "2": channel("sensors/ok")}, _invalid=True)
        ]
        # Channels that are no list, and (below) a channel without a sid
        labnode = [uid_sensor(SENSOR_LN, 7, "garbage", _invalid=True)]
        tinkerforge[0]["channels"].append({"topic": "sensors/no-sid"})
        graph = build_graph(hosts, generic_sensors, tinkerforge, labnode)
        nodes = self.nodes(graph)
        kraken = nodes["kraken:node-42"]
        self.assertTrue(kraken["invalid"])
        self.assertEqual(kraken["flags"], ["invalid"])
        self.assertTrue(nodes[f"host:{HOST_GPIB}"]["invalid"])
        self.assertFalse(nodes[f"host:{HOST_TF}"]["invalid"])
        self.assertEqual(nodes[f"sensor:generic:{SENSOR_DMM}"]["flags"], ["invalid"])
        self.assertTrue(nodes[f"sensor:tinkerforge:{SENSOR_TF}"]["invalid"])
        self.assertEqual(nodes[f"sensor:tinkerforge:{SENSOR_TF}"]["data"]["channels"], 4)
        self.assertEqual(nodes[f"sensor:labnode:{SENSOR_LN}"]["data"]["channels"], 0)
        self.assertEqual(
            {node["id"]: node["data"]["sid"] for node in graph["nodes"] if node["kind"] == "channel"},
            {"channel:sensors/no-sid": None, "channel:sensors/ok": "2"},
        )
        self.assertEqual(graph["stats"]["invalid"], 5)
        json.dumps(graph)
