import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  COLUMNS,
  CROSS_OFFSET,
  EDGE_RADIUS,
  edgePath,
  edgeTrunks,
  layoutForest,
  sparklinePoints,
  treeParents,
  trunkX,
} from "../topology/layout.js";
import {
  buildForest,
  filterGraph,
  formatUid,
  hostConnections,
  isEmptyGraph,
  lineage,
  liveMap,
  matchesQuery,
  searchGraph,
  MQTT_ONLY_TEXT,
  neighbours,
  nodeCounts,
  prepareGraph,
  receivingCount,
  reportedHostCounts,
  topicsOf,
} from "../topology/model.js";
import {
  channelValueText,
  channelValueTitle,
  formatAge,
  isLiveEdge,
  hasNodeLogs,
  hostCountTitle,
  kindLabel,
  LOGS_ID,
  nodeSubtitle,
  nodeTitle,
  nodeWarnings,
  panelAlerts,
  panelFields,
  renderChannelValue,
  renderColumnLabels,
  renderEdges,
  raiseLiveEdges,
  renderLegend,
  renderLogs,
  LOG_LEVELS,
  renderNode,
  renderPanel,
  renderSparkline,
  showCount,
  statTile,
  onlineState,
} from "../topology/render.js";
import {
  DEFAULT_FILTERS,
  HOVER_DELAY,
  RELOAD_DELAY,
  RETRY_INTERVAL,
  autoMount,
  graphErrorMessage,
  isRetryable,
  mount,
  readView,
  viewParams,
} from "../pages/topology.js";
import { ApiError } from "../lib/api.js";
import { LIVE_HINT } from "../config/stream.js";
import { formatDateTime } from "../lib/format.js";
import { h } from "../lib/dom.js";
import { ZERO_UUID, setKnownNodes } from "../config/nodes.js";
import { FakeLiveSocket, changeStream, fakeFetch, fakeHistory, fakeLocation, jsonResponse, tick } from "./helpers.js";

// Generated with topology.graph.build_graph from sample documents: two Kraken nodes, four hosts (one disabled, one
// without hostname), generic, Tinkerforge and LabNode sensors, an orphan, an invalid document and a topic conflict.
// prettier-ignore
const GRAPH_JSON = {"nodes":[{"id":"kraken:any","kind":"kraken","label":"Any node (unassigned)","enabled":true,"invalid":false,"flags":[],"data":{"node_id":null,"virtual":true},"ref":null},{"id":"kraken:a4777632-3de5-4682-a0a7-3f86d879c74d","kind":"kraken","label":"Kraken a4777632-3de5-4682-a0a7-3f86d879c74d","enabled":true,"invalid":false,"flags":[],"data":{"node_id":"a4777632-3de5-4682-a0a7-3f86d879c74d","virtual":false},"ref":null},{"id":"host:h-null","kind":"host","label":"h-null","enabled":true,"invalid":false,"flags":[],"data":{"hostname":null,"port":null,"pad":null,"sad":null,"driver":"generic_ethernet","node_id":null,"description":null,"reconnect_interval":null,"self_enabled":true},"ref":{"collection":"hosts","id":"h-null"}},{"id":"host:h-off","kind":"host","label":"Old bench","enabled":false,"invalid":false,"flags":["disabled"],"data":{"hostname":"10.0.0.5","port":5025,"pad":null,"sad":null,"driver":"generic_ethernet","node_id":null,"description":null,"reconnect_interval":null,"self_enabled":false},"ref":{"collection":"hosts","id":"h-off"}},{"id":"host:h-gpib","kind":"host","label":"Prologix GPIB","enabled":true,"invalid":false,"flags":[],"data":{"hostname":"192.168.1.40","port":1234,"pad":22,"sad":0,"driver":"prologix_gpib","node_id":"a4777632-3de5-4682-a0a7-3f86d879c74d","description":"GPIB bridge","reconnect_interval":null,"self_enabled":true},"ref":{"collection":"hosts","id":"h-gpib"}},{"id":"host:h-tf","kind":"host","label":"Tinkerforge lab","enabled":true,"invalid":false,"flags":[],"data":{"hostname":"192.168.1.60","port":4223,"pad":null,"sad":null,"driver":"tinkerforge","node_id":"a4777632-3de5-4682-a0a7-3f86d879c74d","description":null,"reconnect_interval":null,"self_enabled":true},"ref":{"collection":"hosts","id":"h-tf"}},{"id":"discovery:labnode","kind":"discovery","label":"LabNode devices — matched by UID at runtime","enabled":false,"invalid":false,"flags":["no_hosts"],"data":{"driver":"labnode","collection":"labnode-sensors","hosts":0},"ref":null},{"id":"discovery:tinkerforge","kind":"discovery","label":"Tinkerforge devices — matched by UID at runtime","enabled":true,"invalid":false,"flags":[],"data":{"driver":"tinkerforge","collection":"tinkerforge-sensors","hosts":1},"ref":null},{"id":"orphans","kind":"orphans","label":"Missing host","enabled":false,"invalid":false,"flags":[],"data":{},"ref":null},{"id":"sensor:tinkerforge:s-bad","kind":"sensor","label":"Broken bricklet","enabled":true,"invalid":true,"flags":["invalid"],"data":{"subkind":"tinkerforge","self_enabled":true,"description":null,"uid":"bad","channels":0},"ref":{"collection":"tinkerforge-sensors","id":"s-bad"}},{"id":"sensor:generic:s-dmm","kind":"sensor","label":"HP 3458A DMM","enabled":true,"invalid":false,"flags":[],"data":{"subkind":"generic","self_enabled":true,"description":"Voltage reference","driver":"hp3458a","host":"h-gpib","interval":1.0,"topic":"lab/dmm","unit":"V"},"ref":{"collection":"generic-sensors","id":"s-dmm"}},{"id":"sensor:tinkerforge:s-tf","kind":"sensor","label":"Humidity bricklet","enabled":true,"invalid":false,"flags":[],"data":{"subkind":"tinkerforge","self_enabled":true,"description":"Next to the table","uid":125633,"channels":2},"ref":{"collection":"tinkerforge-sensors","id":"s-tf"}},{"id":"sensor:generic:s-orphan","kind":"sensor","label":"Lost DMM","enabled":false,"invalid":false,"flags":["orphan"],"data":{"subkind":"generic","self_enabled":true,"description":null,"driver":"keithley","host":"missing","interval":null,"topic":"lab/dmm","unit":"V"},"ref":{"collection":"generic-sensors","id":"s-orphan"}},{"id":"sensor:generic:s-old","kind":"sensor","label":"Old sensor","enabled":false,"invalid":false,"flags":[],"data":{"subkind":"generic","self_enabled":true,"description":null,"driver":null,"host":"h-off","interval":null,"topic":"lab/old","unit":null},"ref":{"collection":"generic-sensors","id":"s-old"}},{"id":"sensor:labnode:s-ln","kind":"sensor","label":"PID controller","enabled":false,"invalid":false,"flags":["disabled"],"data":{"subkind":"labnode","self_enabled":false,"description":null,"uid":3,"channels":1},"ref":{"collection":"labnode-sensors","id":"s-ln"}},{"id":"channel:lab/dmm","kind":"channel","label":"lab/dmm","enabled":true,"invalid":false,"flags":["conflict"],"data":{"topic":"lab/dmm","unit":"V","sid":null,"interval":1.0,"sensor":"s-dmm","description":"Voltage reference","publishers":[{"sensor":"s-dmm","node":"sensor:generic:s-dmm","sid":null,"interval":1.0,"unit":"V"},{"sensor":"s-orphan","node":"sensor:generic:s-orphan","sid":null,"interval":null,"unit":"V"}]},"ref":null},{"id":"channel:lab/humidity","kind":"channel","label":"lab/humidity","enabled":true,"invalid":false,"flags":[],"data":{"topic":"lab/humidity","unit":"%","sid":"0","interval":1.0,"sensor":"s-tf","description":null,"publishers":[{"sensor":"s-tf","node":"sensor:tinkerforge:s-tf","sid":"0","interval":1.0,"unit":"%"}]},"ref":null},{"id":"channel:lab/old","kind":"channel","label":"lab/old","enabled":false,"invalid":false,"flags":[],"data":{"topic":"lab/old","unit":null,"sid":null,"interval":null,"sensor":"s-old","description":null,"publishers":[{"sensor":"s-old","node":"sensor:generic:s-old","sid":null,"interval":null,"unit":null}]},"ref":null},{"id":"channel:lab/pid","kind":"channel","label":"lab/pid","enabled":false,"invalid":false,"flags":[],"data":{"topic":"lab/pid","unit":null,"sid":"0","interval":1000,"sensor":"s-ln","description":null,"publishers":[{"sensor":"s-ln","node":"sensor:labnode:s-ln","sid":"0","interval":1000,"unit":null}]},"ref":null},{"id":"channel:lab/temp","kind":"channel","label":"lab/temp","enabled":true,"invalid":false,"flags":[],"data":{"topic":"lab/temp","unit":"°C","sid":"1","interval":1.0,"sensor":"s-tf","description":null,"publishers":[{"sensor":"s-tf","node":"sensor:tinkerforge:s-tf","sid":"1","interval":1.0,"unit":"°C"}]},"ref":null}],"edges":[{"id":"connects:host:h-gpib->sensor:generic:s-dmm","source":"host:h-gpib","target":"sensor:generic:s-dmm","kind":"connects"},{"id":"connects:host:h-off->sensor:generic:s-old","source":"host:h-off","target":"sensor:generic:s-old","kind":"connects"},{"id":"connects:orphans->sensor:generic:s-orphan","source":"orphans","target":"sensor:generic:s-orphan","kind":"connects"},{"id":"contains:discovery:labnode->sensor:labnode:s-ln","source":"discovery:labnode","target":"sensor:labnode:s-ln","kind":"contains"},{"id":"contains:discovery:tinkerforge->sensor:tinkerforge:s-bad","source":"discovery:tinkerforge","target":"sensor:tinkerforge:s-bad","kind":"contains"},{"id":"contains:discovery:tinkerforge->sensor:tinkerforge:s-tf","source":"discovery:tinkerforge","target":"sensor:tinkerforge:s-tf","kind":"contains"},{"id":"may_discover:host:h-tf->discovery:tinkerforge","source":"host:h-tf","target":"discovery:tinkerforge","kind":"may_discover"},{"id":"publishes:sensor:generic:s-dmm->channel:lab/dmm","source":"sensor:generic:s-dmm","target":"channel:lab/dmm","kind":"publishes"},{"id":"publishes:sensor:generic:s-old->channel:lab/old","source":"sensor:generic:s-old","target":"channel:lab/old","kind":"publishes"},{"id":"publishes:sensor:generic:s-orphan->channel:lab/dmm","source":"sensor:generic:s-orphan","target":"channel:lab/dmm","kind":"publishes"},{"id":"publishes:sensor:labnode:s-ln->channel:lab/pid","source":"sensor:labnode:s-ln","target":"channel:lab/pid","kind":"publishes"},{"id":"publishes:sensor:tinkerforge:s-tf->channel:lab/humidity","source":"sensor:tinkerforge:s-tf","target":"channel:lab/humidity","kind":"publishes"},{"id":"publishes:sensor:tinkerforge:s-tf->channel:lab/temp","source":"sensor:tinkerforge:s-tf","target":"channel:lab/temp","kind":"publishes"},{"id":"serves:kraken:a4777632-3de5-4682-a0a7-3f86d879c74d->host:h-gpib","source":"kraken:a4777632-3de5-4682-a0a7-3f86d879c74d","target":"host:h-gpib","kind":"serves"},{"id":"serves:kraken:a4777632-3de5-4682-a0a7-3f86d879c74d->host:h-tf","source":"kraken:a4777632-3de5-4682-a0a7-3f86d879c74d","target":"host:h-tf","kind":"serves"},{"id":"serves:kraken:any->host:h-null","source":"kraken:any","target":"host:h-null","kind":"serves"},{"id":"serves:kraken:any->host:h-off","source":"kraken:any","target":"host:h-off","kind":"serves"}],"stats":{"kraken_nodes":1,"hosts":4,"sensors":6,"channels":5,"disabled":7,"invalid":1,"orphans":1,"conflicts":1,"nodes":20,"edges":17}};

const graph = () => structuredClone(GRAPH_JSON);
const KRAKEN = "kraken:a4777632-3de5-4682-a0a7-3f86d879c74d";
const NODE = "a4777632-3de5-4682-a0a7-3f86d879c74d";
const TF = "sensor:tinkerforge:s-tf";
const DMM = "sensor:generic:s-dmm";
const LN = "sensor:labnode:s-ln";
const byIdOf = (prepared) => new Map(prepared.nodes.map((node) => [node.id, node]));
// The hosts of the Kraken nodes see the humidity bricklet only (GET /api/live/devices/).
const DEVICES = [
  {
    node_id: "00000000-0000-0000-0000-000000000000",
    host_uuid: "H-TF",
    device_uuid: "S-TF",
    label: "Humidity",
    driver: "Humidity Bricklet 2.0",
    enabled: true,
    started: 1,
  },
];

// The device types of GET /api/config/schema/ (a small part of them), by collection
const DEVICE_TYPES = {
  "tinkerforge-sensors": {
    283: { name: "Humidity Bricklet 2.0", channels: [{ sid: 0, name: "get_humidity" }] },
  },
  "labnode-sensors": { 0: { name: "PID Controller", channels: [{ sid: -1, name: "GET_INPUT" }] } },
  "generic-sensors": null,
};

describe("topology model", () => {
  it("finds the lineage of a node: its ancestors, its descendants and the edges between them", () => {
    // a -> b -> d, a -> c -> d (a diamond), d -> e; x -> c; f is not related
    const edge = (source, target) => ({ source, target });
    const edges = [edge("a", "b"), edge("a", "c"), edge("b", "d"), edge("c", "d"), edge("d", "e"), edge("x", "c")];
    edges.push(edge("f", "g"));
    const ofD = lineage("d", edges);
    assert.deepEqual([...ofD.nodes].sort(), ["a", "b", "c", "d", "e", "x"]);
    assert.deepEqual(new Set(ofD.edges), new Set(edges.slice(0, 6)));
    // Only up and down: the siblings of a node (b and x for c) are not in its lineage
    const ofC = lineage("c", edges);
    assert.deepEqual([...ofC.nodes].sort(), ["a", "c", "d", "e", "x"]);
    assert.deepEqual(new Set(ofC.edges), new Set([edges[1], edges[3], edges[4], edges[5]]));
    assert.deepEqual(lineage("alone", edges), { nodes: new Set(["alone"]), edges: new Set() });
  });

  it("names the channels of the devices whose type is known", () => {
    const devices = [
      { ...DEVICES[0], uid: 125633, device_type: 283 },
      { host_uuid: "H-LN", device_uuid: "s-ln", uid: 3, device_type: 0 },
    ];
    const withLost = graph();
    // A publisher whose sensor is not in the graph
    withLost.nodes
      .find((node) => node.id === "channel:lab/dmm")
      .data.publishers.push({ sensor: "x", node: "x", sid: "1" });
    const byId = byIdOf(prepareGraph(withLost, devices, [], [], DEVICE_TYPES));
    assert.equal(byId.get("channel:lab/humidity").channelName, "get_humidity (0)");
    assert.deepEqual(byId.get("channel:lab/humidity").publisherNames, ["Humidity bricklet · get_humidity (0)"]);
    // A sid the device type does not list
    assert.equal(byId.get("channel:lab/temp").channelName, "(1)");
    assert.equal(byId.get("channel:lab/pid").channelName, "(0)");
    // Generic sensors have no sid, unknown publishers no device
    assert.equal(byId.get("channel:lab/dmm").channelName, null);
    assert.deepEqual(byId.get("channel:lab/dmm").publisherNames, ["HP 3458A DMM", "Lost DMM", "x (sid 1)"]);
    assert.equal(byId.get(TF).channelName, null);
    // Without the type, the sids are shown
    const plain = byIdOf(prepareGraph(graph(), devices));
    assert.equal(plain.get("channel:lab/humidity").channelName, null);
    assert.deepEqual(plain.get("channel:lab/humidity").publisherNames, ["Humidity bricklet (sid 0)"]);
    // A channel without publishers
    const empty = graph();
    empty.nodes.find((node) => node.id === "channel:lab/old").data.publishers = [];
    assert.equal(byIdOf(prepareGraph(empty, devices, [], [], DEVICE_TYPES)).get("channel:lab/old").channelName, null);
  });

  it("replaces discovery groups by runtime edges to the hosts that see the sensor and annotates nodes", () => {
    const prepared = prepareGraph(graph(), DEVICES);
    assert.equal(
      prepared.nodes.some((node) => node.kind === "discovery"),
      false,
    );
    assert.equal(
      prepared.edges.some((edge) => edge.kind === "may_discover" || edge.kind === "contains"),
      false,
    );
    const runtime = prepared.edges.filter((edge) => edge.kind === "runtime");
    assert.deepEqual(
      runtime.map((edge) => edge.id),
      [`runtime:host:h-tf->${TF}`],
    );
    const byId = byIdOf(prepared);
    assert.equal(byId.get(TF).runtime, "tinkerforge");
    assert.equal(byId.get(TF).notFound, false);
    assert.equal(byId.get("sensor:tinkerforge:s-bad").notFound, true);
    assert.equal(byId.get(LN).notFound, true);
    assert.equal(byId.get(DMM).notFound, false);
    // Without devices no sensor is linked; a device of another host or sensor config links nothing either
    assert.equal(
      prepareGraph(graph()).edges.some((edge) => edge.kind === "runtime"),
      false,
    );
    const other = [
      { ...DEVICES[0], host_uuid: "h-gpib" },
      { ...DEVICES[0], device_uuid: "s-other" },
    ];
    assert.equal(
      prepareGraph(graph(), other).edges.some((edge) => edge.kind === "runtime"),
      false,
    );
    // Devices are matched by the id of their sensor config, never by their uid, which can be changed
    const labnode = graph();
    labnode.nodes.push({
      id: "host:h-ln",
      kind: "host",
      label: "LabNode",
      enabled: true,
      flags: [],
      data: { driver: "labnode" },
      ref: { collection: "hosts", id: "h-ln" },
    });
    labnode.edges.push({ id: "m", source: "host:h-ln", target: "discovery:labnode", kind: "may_discover" });
    const ln = { host_uuid: "h-ln", uid: 999, device_uuid: "S-LN" };
    assert.deepEqual(
      prepareGraph(labnode, [ln])
        .edges.filter((edge) => edge.kind === "runtime")
        .map((edge) => edge.id),
      [`runtime:host:h-ln->${LN}`],
    );
    assert.equal(
      prepareGraph(labnode, [{ ...ln, device_uuid: "s-other", uid: 3 }]).edges.some((edge) => edge.kind === "runtime"),
      false,
    );
    assert.equal(byId.get(TF).column, 2);
    assert.equal(byId.get(LN).noHosts, true);
    assert.equal(byId.get(DMM).runtime, null);
    assert.equal(byId.get(DMM).noHosts, false);
    assert.equal(byId.get(KRAKEN).hostCount, 2);
    assert.equal(byId.get("kraken:any").hostCount, 2);
    assert.equal(byId.get(DMM).hostCount, null);
    assert.deepEqual(
      prepared.nodes.map((node) => node.order),
      prepared.nodes.map((_, index) => index),
    );
  });

  it("counts Kraken nodes without hosts as zero", () => {
    const prepared = prepareGraph({
      nodes: [{ id: "kraken:any", kind: "kraken", label: "Any", enabled: true, flags: [], data: {} }],
      edges: [],
      stats: {},
    });
    assert.equal(prepared.nodes[0].hostCount, 0);
  });

  it("detects empty graphs", () => {
    assert.equal(isEmptyGraph({ stats: { hosts: 0, sensors: 0 } }), true);
    assert.equal(isEmptyGraph({ stats: { hosts: 0, sensors: 1 } }), false);
    assert.equal(isEmptyGraph(graph()), false);
  });

  it("filters channels and disabled nodes with their edges", () => {
    const prepared = prepareGraph(graph());
    assert.equal(filterGraph(prepared).nodes.length, prepared.nodes.length);
    const noChannels = filterGraph(prepared, { channels: false });
    assert.equal(
      noChannels.nodes.some((node) => node.kind === "channel"),
      false,
    );
    assert.equal(
      noChannels.edges.some((edge) => edge.kind === "publishes"),
      false,
    );
    const enabledOnly = filterGraph(prepared, { disabled: false });
    assert.ok(enabledOnly.nodes.every((node) => node.enabled));
    assert.ok(enabledOnly.nodes.some((node) => node.id === "kraken:any"));
    assert.equal(
      enabledOnly.nodes.some((node) => node.id === "orphans"),
      false,
    );
  });

  it("drops Any node without hosts", () => {
    // Every host has a Kraken node
    const assigned = graph();
    assigned.edges = assigned.edges.filter((edge) => edge.source !== "kraken:any");
    assert.equal(
      filterGraph(prepareGraph(assigned)).nodes.some((node) => node.id === "kraken:any"),
      false,
    );
    // Its hosts are all disabled: it is dropped even if the disabled hosts are shown, with its hosts, their sensors and
    // channels
    const disabled = graph();
    disabled.nodes.find((node) => node.id === "host:h-null").enabled = false;
    const prepared = prepareGraph(disabled);
    const ids = filterGraph(prepared, { inactive: false }).nodes.map((node) => node.id);
    for (const id of ["kraken:any", "host:h-null", "host:h-off", "sensor:generic:s-old", "channel:lab/old"]) {
      assert.equal(ids.includes(id), false, id);
    }
    assert.ok(ids.includes(KRAKEN) && ids.includes(DMM));
    // Showing the inactive nodes shows it with its disabled hosts
    assert.equal(filterGraph(prepared).nodes.length, prepared.nodes.length);
    const enabledOnly = filterGraph(prepared, { disabled: false });
    assert.equal(
      enabledOnly.nodes.some((node) => node.id === "kraken:any"),
      false,
    );
    assert.equal(
      enabledOnly.edges.some((edge) => edge.source === "kraken:any"),
      false,
    );
  });

  it("marks the Kraken nodes of the configuration database that did not publish their status", () => {
    const krakens = (...args) => prepareGraph(graph(), ...args).nodes.filter((node) => node.kind === "kraken");
    assert.deepEqual(
      krakens().map((node) => [node.id, node.unseen]),
      [
        ["kraken:any", false],
        [KRAKEN, true],
      ],
    );
    setKnownNodes([{ node_id: NODE.toUpperCase(), online: false, label: "Lab 1" }]);
    try {
      assert.deepEqual(
        krakens().map((node) => node.unseen),
        [false, false],
      );
    } finally {
      setKnownNodes([]);
    }
  });

  it("counts the hosts a running Kraken node reports, each once, connected or not", () => {
    const OTHER = "0f2c4b6a-2222-4222-8333-944455556666";
    const served = (node_id, host_uuid, online = true) => ({ node_id, host_uuid, online });
    assert.deepEqual(
      [
        ...reportedHostCounts([
          served(NODE, "h-gpib"),
          served(NODE.toUpperCase(), "H-GPIB"), // the same host
          served(NODE, "h-null", false), // its transport is not connected
          served(OTHER, "h-null", null),
        ]),
      ],
      [
        [NODE, 2],
        [OTHER, 1],
      ],
    );
    assert.deepEqual([...reportedHostCounts([])], []);
  });

  it("shows the hosts a running Kraken node reports, the configured ones otherwise", () => {
    const BENCH = "0f2c4b6a-1111-4222-8333-944455556666";
    const SPARE = "0f2c4b6a-2222-4222-8333-944455556666";
    // Lab 1 is configured for h-gpib and h-tf, but serves h-gpib and the unassigned hosts. The bench node is not
    // configured for any host and serves the unassigned ones only. The spare node stopped.
    const hosts = [
      { node_id: NODE, host_uuid: "h-gpib", online: true },
      { node_id: NODE, host_uuid: "h-null", online: false },
      { node_id: NODE, host_uuid: "h-off", online: true },
      { node_id: BENCH, host_uuid: "h-null", online: true },
      { node_id: BENCH, host_uuid: "H-NULL", online: true },
      { node_id: BENCH, host_uuid: "h-off", online: null },
    ];
    const krakens = () =>
      Object.fromEntries(
        prepareGraph(graph(), [], [BENCH, SPARE], hosts)
          .nodes.filter((node) => node.kind === "kraken")
          .map((node) => [node.id, [node.hostCount, node.reportedHosts]]),
      );
    setKnownNodes([
      { node_id: NODE, online: true, label: "Lab 1", started: 1 },
      { node_id: BENCH.toUpperCase(), online: true, label: "Bench", started: 1 },
      { node_id: SPARE, online: false, label: "Spare", started: 1 },
    ]);
    try {
      assert.deepEqual(krakens(), {
        "kraken:any": [2, null], // never reports: the unassigned hosts of the configuration
        [KRAKEN]: [2, 3],
        [`kraken:${BENCH}`]: [0, 2],
        [`kraken:${SPARE}`]: [0, null],
      });
      // A node whose online state is unknown reports nothing either
      setKnownNodes([{ node_id: NODE, online: null, label: "Lab 1", started: 1 }]);
      assert.deepEqual(krakens()[KRAKEN], [2, null]);
    } finally {
      setKnownNodes([]);
    }
    // Never seen on MQTT
    assert.deepEqual(krakens()[KRAKEN], [2, null]);
  });

  it("sorts the Kraken nodes by the name they are shown by: Any node, the named ones, then the others by id", () => {
    const id = (digit) => `${digit.repeat(8)}-1111-4222-8333-944455556666`;
    // Configured Kraken nodes (as the graph sorts them, by "Kraken <node id>") and some only seen on MQTT
    const configured = graph();
    const anyIndex = configured.nodes.findIndex((node) => node.id === "kraken:any");
    const kraken = (digit) => ({
      id: `kraken:${id(digit)}`,
      kind: "kraken",
      label: `Kraken ${id(digit)}`,
      enabled: true,
      invalid: false,
      flags: [],
      data: { node_id: id(digit), virtual: false },
      ref: null,
    });
    configured.nodes.splice(anyIndex + 1, 0, ...["1", "3", "5", "7", "9"].map(kraken));
    setKnownNodes([
      { node_id: id("a"), label: "Pi 10" }, // MQTT only
      { node_id: id("1"), label: "pi 2" }, // configured
      { node_id: id("b"), label: "Pi 2" }, // MQTT only
      { node_id: id("3"), label: "bench" }, // configured
      { node_id: id("c"), label: null }, // MQTT only, without a label
      { node_id: id("f"), label: "Same" }, // MQTT only
      { node_id: id("5"), label: "Same" }, // configured
      { node_id: id("7"), online: true }, // configured, without a label
    ]);
    try {
      const mqtt = ["a", "b", "c", "d", "f", "0"].map(id);
      const prepared = prepareGraph(configured, [], mqtt);
      const krakens = prepared.nodes.filter((node) => node.kind === "kraken");
      assert.deepEqual(
        krakens.map((node) => node.label),
        [
          "Any node (unassigned)",
          "bench",
          "Pi 2",
          "pi 2",
          "Pi 10",
          "Same",
          "Same",
          `Kraken ${id("0")}`,
          `Kraken ${id("7")}`,
          `Kraken ${id("9")}`,
          `Kraken ${NODE}`, // the Kraken node of the fixture
          `Kraken ${id("c")}`,
          `Kraken ${id("d")}`,
        ],
      );
      // Ties by id, configured and MQTT-only nodes interleaved
      assert.deepEqual(
        krakens.slice(5, 7).map((node) => [node.data.node_id, node.mqttOnly]),
        [
          [id("5"), false],
          [id("f"), true],
        ],
      );
      assert.deepEqual(
        krakens.slice(7).map((node) => node.mqttOnly),
        [true, false, false, false, true, true],
      );
      // The order of the layout follows; the other columns keep the API order, after the Kraken nodes
      assert.deepEqual(
        krakens.map((node) => node.order),
        krakens.map((_, index) => index),
      );
      const others = prepareGraph(graph()).nodes.filter((node) => node.kind !== "kraken");
      assert.deepEqual(
        prepared.nodes.slice(krakens.length).map((node) => node.id),
        others.map((node) => node.id),
      );
      assert.deepEqual(
        buildForest(prepared)
          .slice(0, krakens.length)
          .map((tree) => tree.id),
        krakens.map((node) => node.id),
      );
      // A node that publishes its label later moves to its place
      setKnownNodes([{ node_id: id("9"), label: "Lab 3" }]);
      const later = prepareGraph(configured, [], mqtt).nodes.filter((node) => node.kind === "kraken");
      assert.deepEqual(
        later.slice(0, 3).map((node) => node.label),
        ["Any node (unassigned)", "Lab 3", `Kraken ${id("0")}`],
      );
    } finally {
      setKnownNodes([]);
    }
  });

  it("adds the Kraken nodes only seen on MQTT, sorted with the other Kraken nodes", () => {
    const MQTT = "0f2c4b6a-1111-4222-8333-944455556666";
    const prepared = prepareGraph(
      graph(),
      [],
      [NODE.toUpperCase(), "FFFFFFFF-1111-4222-8333-944455556666", MQTT.toUpperCase(), MQTT],
    );
    const krakens = prepared.nodes.filter((node) => node.kind === "kraken");
    assert.deepEqual(
      krakens.map((node) => node.id),
      ["kraken:any", `kraken:${MQTT}`, KRAKEN, "kraken:ffffffff-1111-4222-8333-944455556666"],
    );
    assert.deepEqual(
      krakens.map((node) => node.order),
      [0, 1, 2, 3],
    );
    assert.equal(prepared.nodes[4].kind, "host");
    const mqtt = krakens[1];
    assert.equal(mqtt.mqttOnly, true);
    assert.equal(mqtt.hostCount, 0);
    assert.equal(mqtt.label, `Kraken ${MQTT}`);
    assert.deepEqual(mqtt.data, { node_id: MQTT, virtual: false, description: MQTT_ONLY_TEXT });
    assert.equal(mqtt.ref, null);
    assert.equal(krakens[2].mqttOnly, false);
    // Drawn and hidden Kraken nodes, without the virtual "Any node"
    assert.deepEqual(nodeCounts(prepared.nodes, prepared.nodes).kraken, { drawn: 3, hidden: 0 });
    assert.deepEqual(nodeCounts(prepared.nodes, filterGraph(prepared, { inactive: false }).nodes).kraken, {
      drawn: 1,
      hidden: 2,
    });
    // Without other Kraken nodes, they come first
    const bare = { nodes: graph().nodes.filter((node) => node.kind !== "kraken"), edges: [] };
    assert.equal(prepareGraph(bare, [], [MQTT]).nodes[0].id, `kraken:${MQTT}`);
  });

  it("counts the nodes drawn and hidden by the filters and the search, the devices without a config as sensors", () => {
    const devices = [...DEVICES, { ...DEVICES[0], device_uuid: "d-new", configured: false }];
    const prepared = prepareGraph(graph(), devices);
    const counts = (options, query = "") =>
      nodeCounts(prepared.nodes, searchGraph(filterGraph(prepared, options), query).nodes);
    const { stats } = graph();
    const total = (count) => Object.values(count).map(({ drawn, hidden }) => drawn + hidden);
    // Everything shown: nothing is hidden; the device without a config counts as a sensor, unlike in the stats
    const all = counts({ inactive: true, hideUnconfigured: false });
    assert.deepEqual(all, {
      kraken: { drawn: 1, hidden: 0 },
      host: { drawn: stats.hosts, hidden: 0 },
      sensor: { drawn: stats.sensors + 1, hidden: 0 },
      channel: { drawn: stats.channels, hidden: 0 },
    });
    // The filters of the page by default: the disabled host, sensors and channels are hidden
    const defaults = { disabled: false, inactive: false, hideUnconfigured: true };
    assert.deepEqual(counts(defaults), {
      kraken: { drawn: 1, hidden: 0 },
      host: { drawn: 3, hidden: 1 },
      sensor: { drawn: 3, hidden: 4 },
      channel: { drawn: 3, hidden: 2 },
    });
    assert.deepEqual(counts({ ...defaults, channels: false }).channel, { drawn: 0, hidden: 5 });
    // Only the devices without a config: their host and Kraken node are drawn
    assert.deepEqual(counts({ unconfigured: true }), {
      kraken: { drawn: 1, hidden: 0 },
      host: { drawn: 1, hidden: 3 },
      sensor: { drawn: 1, hidden: 6 },
      channel: { drawn: 0, hidden: 5 },
    });
    // The search hides the branches without a hit; the nodes around the hits are drawn
    assert.deepEqual(counts(defaults, "dm6"), {
      kraken: { drawn: 1, hidden: 0 },
      host: { drawn: 1, hidden: 3 },
      sensor: { drawn: 1, hidden: 6 },
      channel: { drawn: 2, hidden: 3 },
    });
    assert.deepEqual(counts(defaults, "no such node").host, { drawn: 0, hidden: 4 });
    // Drawn + hidden is always the total
    const expected = [1, stats.hosts, stats.sensors + 1, stats.channels];
    for (const count of [counts(defaults), counts({ unconfigured: true }), counts(defaults, "dm6")]) {
      assert.deepEqual(total(count), expected);
    }
  });

  it("hides the inactive Kraken nodes unless asked to show them", () => {
    const MQTT = "0f2c4b6a-1111-4222-8333-944455556666";
    const prepared = prepareGraph(graph(), [], [MQTT]);
    const krakens = (options) =>
      filterGraph(prepared, options)
        .nodes.filter((node) => node.kind === "kraken")
        .map((node) => node.id);
    assert.deepEqual(krakens(), ["kraken:any", `kraken:${MQTT}`, KRAKEN]);
    assert.deepEqual(krakens({ inactive: false }), ["kraken:any", KRAKEN]);
    // A node whose hosts are all disabled is inactive as well, whether the disabled hosts are shown or not
    const disabled = graph();
    for (const node of disabled.nodes.filter((node) => node.kind === "host")) {
      node.enabled = false;
    }
    const hidden = prepareGraph(disabled, [], [MQTT]);
    const ids = (options) =>
      filterGraph(hidden, options)
        .nodes.filter((node) => node.kind === "kraken")
        .map((node) => node.id);
    assert.deepEqual(ids({ disabled: false }), [`kraken:${MQTT}`, KRAKEN]);
    assert.deepEqual(ids({ disabled: true }), ["kraken:any", `kraken:${MQTT}`, KRAKEN]);
    assert.deepEqual(ids({ disabled: false, inactive: false }), []);
    assert.deepEqual(ids({ disabled: true, inactive: false }), []);
    // Everything below them goes as well, unless it has another shown parent: lab/dmm is also published by the orphan
    const shown = filterGraph(hidden, { inactive: false });
    const kept = shown.nodes.map((node) => node.id);
    for (const id of [KRAKEN, "kraken:any", "host:h-gpib", DMM, "sensor:generic:s-old", "channel:lab/old"]) {
      assert.equal(kept.includes(id), false, id);
    }
    // lab/dmm stays with the orphan; the Tinkerforge sensors are matched at runtime and seen by no host
    for (const id of ["channel:lab/dmm", "sensor:generic:s-orphan", TF, "channel:lab/temp"]) {
      assert.ok(kept.includes(id), id);
    }
    assert.equal(
      shown.edges.some((edge) => edge.source === DMM),
      false,
    );
    assert.ok(buildForest(shown).length);
  });

  it("treats a Kraken node that reports hosts at runtime as active", () => {
    const BENCH = "0f2c4b6a-1111-4222-8333-944455556666";
    const served = (node_id, host_uuid) => ({ node_id, host_uuid, online: true });
    // Lab 1 is configured for hosts that are all disabled; the bench node is only seen on MQTT
    const disabled = graph();
    for (const node of disabled.nodes.filter((node) => node.kind === "host")) {
      node.enabled = false;
    }
    const krakens = (hosts, options) =>
      filterGraph(prepareGraph(disabled, [], [BENCH], hosts), { disabled: false, ...options })
        .nodes.filter((node) => node.kind === "kraken")
        .map((node) => node.id);
    setKnownNodes([
      { node_id: NODE, online: true, label: "Lab 1", started: 1 },
      { node_id: BENCH, online: true, label: "Bench", started: 1 },
    ]);
    try {
      // Neither reports a host: both are inactive
      assert.deepEqual(krakens([], { inactive: false }), []);
      // The bench node serves the unassigned hosts: it is active, with nothing below it
      const bench = [served(BENCH, "h-null")];
      assert.deepEqual(krakens(bench, { inactive: false }), [`kraken:${BENCH}`]);
      // Lab 1 reports a host as well: it is shown, but its disabled hosts stay hidden
      const both = [...bench, served(NODE, "h-gpib")];
      const shown = filterGraph(prepareGraph(disabled, [], [BENCH], both), { disabled: false, inactive: false });
      assert.deepEqual(
        shown.nodes.filter((node) => node.kind === "kraken" || node.kind === "host").map((node) => node.id),
        [`kraken:${BENCH}`, KRAKEN],
      );
      // It stops: the bench node is inactive again
      assert.deepEqual(krakens([served(NODE, "h-gpib")], { inactive: false }), [KRAKEN]);
      // With the inactive nodes shown, nothing changes
      assert.deepEqual(krakens([], {}), [`kraken:${BENCH}`, KRAKEN]);
      assert.deepEqual(krakens(both, {}), [`kraken:${BENCH}`, KRAKEN]);
      // A node that stopped reports nothing, whatever the hosts list says
      setKnownNodes([{ node_id: BENCH, online: false, label: "Bench", started: 1 }]);
      assert.deepEqual(krakens(bench, { inactive: false }), []);
    } finally {
      setKnownNodes([]);
    }
  });

  it("builds the forest in tree order, placing shared children under their first parent", () => {
    const forest = buildForest(prepareGraph(graph(), DEVICES));
    // Sensors matched at runtime that no host sees have no parent
    assert.deepEqual(
      forest.map((root) => root.id),
      ["kraken:any", KRAKEN, "orphans", "sensor:tinkerforge:s-bad", LN],
    );
    const kraken = forest[1];
    assert.deepEqual(
      kraken.children.map((child) => child.id),
      ["host:h-gpib", "host:h-tf"],
    );
    const dmm = kraken.children[0].children[0];
    assert.equal(dmm.id, DMM);
    assert.deepEqual(
      dmm.children.map((child) => child.id),
      ["channel:lab/dmm"],
    );
    // The conflicting topic is published by the orphan too, but only placed once.
    const orphan = forest[2].children[0];
    assert.deepEqual(orphan.children, []);
  });

  it("formats UIDs", () => {
    assert.equal(formatUid(125633, "tinkerforge"), "125633 (Dm6)");
    assert.equal(formatUid("bad", "tinkerforge"), "bad");
    assert.equal(formatUid(3, "labnode"), "3");
    assert.equal(formatUid(null, "tinkerforge"), "–");
    assert.equal(formatUid(undefined, "labnode"), "–");
  });

  it("matches the search query against label, topic, hostname and UID", () => {
    const byId = byIdOf(prepareGraph(graph()));
    assert.equal(matchesQuery(byId.get(TF), "  "), true);
    assert.equal(matchesQuery(byId.get(TF), "HUMID"), true);
    assert.equal(matchesQuery(byId.get(TF), "dm6"), true);
    assert.equal(matchesQuery(byId.get(TF), "125633"), true);
    assert.equal(matchesQuery(byId.get("channel:lab/temp"), "lab/te"), true);
    assert.equal(matchesQuery(byId.get("host:h-gpib"), "192.168.1.40"), true);
    assert.equal(matchesQuery(byId.get(DMM), "dm6"), false);
    assert.equal(matchesQuery(byId.get(LN), "3"), true);
  });

  it("keeps only the branches with a hit of the search", () => {
    const prepared = prepareGraph(graph(), DEVICES);
    const ids = (result) => result.nodes.map((node) => node.id).sort();
    // A sensor: the path up to its Kraken node and its channels
    const humid = searchGraph(prepared, " HUMID ");
    assert.deepEqual([...humid.matched].sort(), ["channel:lab/humidity", TF]);
    assert.deepEqual(ids(humid), ["channel:lab/humidity", "channel:lab/temp", "host:h-tf", KRAKEN, TF].sort());
    assert.ok(humid.edges.every((edge) => humid.matched.has(edge.source) || ids(humid).includes(edge.source)));
    // A channel: the other channel of the sensor is hidden
    assert.deepEqual(ids(searchGraph(prepared, "lab/temp")), ["channel:lab/temp", "host:h-tf", KRAKEN, TF].sort());
    // A host: its sensors and their channels, but not the other publisher of a channel
    const gpib = searchGraph(prepared, "192.168.1.40");
    assert.deepEqual(ids(gpib), ["channel:lab/dmm", "host:h-gpib", KRAKEN, DMM].sort());
    assert.deepEqual(
      gpib.edges.map((edge) => `${edge.source}>${edge.target}`).sort(),
      [`${DMM}>channel:lab/dmm`, `${KRAKEN}>host:h-gpib`, `host:h-gpib>${DMM}`].sort(),
    );
    // No hit: nothing; no query: everything
    assert.deepEqual(searchGraph(prepared, "no such node"), { nodes: [], edges: [], matched: new Set() });
    assert.deepEqual(searchGraph(prepared, "  "), { nodes: prepared.nodes, edges: prepared.edges, matched: null });
  });

  it("collects the topics below a node and its neighbours", () => {
    const prepared = prepareGraph(graph(), DEVICES);
    assert.deepEqual(topicsOf(TF, prepared), ["lab/humidity", "lab/temp"]);
    assert.deepEqual(topicsOf("channel:lab/dmm", prepared), ["lab/dmm"]);
    assert.deepEqual(topicsOf(KRAKEN, prepared), ["lab/dmm", "lab/humidity", "lab/temp"]);
    assert.deepEqual(topicsOf("host:h-null", prepared), []);
    // Numbers by their value, the case does not matter; ties by the topic
    const topics = ["pid10", "PID3", "pid2", "PID2"];
    const many = {
      nodes: [
        { id: "sensor:s", kind: "sensor" },
        ...topics.map((topic) => ({ id: `channel:${topic}`, kind: "channel", data: { topic } })),
      ],
      edges: topics.map((topic) => ({ source: "sensor:s", target: `channel:${topic}` })),
    };
    assert.deepEqual(topicsOf("sensor:s", many), ["PID2", "pid2", "PID3", "pid10"]);
    const { parents, children } = neighbours("channel:lab/dmm", prepared);
    assert.deepEqual(
      parents.map((node) => node.id),
      [DMM, "sensor:generic:s-orphan"],
    );
    assert.deepEqual(children, []);
    assert.deepEqual(
      neighbours(TF, prepared).children.map((node) => node.id),
      ["channel:lab/humidity", "channel:lab/temp"],
    );
  });

  it("indexes live channels and counts receiving channels", () => {
    const prepared = prepareGraph(graph());
    const live = liveMap([
      { topic: "lab/temp", value: 21 },
      { topic: "lab/pid", value: 1 },
      { topic: "other", value: 2 },
    ]);
    assert.equal(live.get("lab/temp").value, 21);
    assert.equal(liveMap(null).size, 0);
    assert.equal(receivingCount(prepared.nodes, live), 2);
  });
});

describe("devices without a config", () => {
  // A Tinkerforge host and a LabNode host, that found devices without a config
  const withLabnodeHost = () => {
    const data = graph();
    data.nodes.push({
      id: "host:H-LN",
      kind: "host",
      label: "Labnode bus",
      enabled: true,
      invalid: false,
      flags: [],
      data: { hostname: "10.0.0.6", port: 4223, pad: null, driver: "labnode", node_id: null },
      ref: { collection: "hosts", id: "H-LN" },
    });
    return data;
  };
  const device = (host, uuid, driver, uid, configured = false) => ({
    node_id: NODE,
    host_uuid: host,
    device_uuid: uuid,
    label: null,
    driver,
    enabled: false,
    uid,
    configured,
    started: 1700000000,
  });
  const FOUND = [
    ...DEVICES,
    device("h-tf", "D-TEMP", "Temperature Bricklet 2.0", 125634),
    device("H-TF", "d-temp", "Temperature Bricklet 2.0", 125634), // seen twice: one node, two runtime edges
    device("h-ln", "d-pid", "", 1042),
    device("missing", "d-gone", "Barometer Bricklet 2.0", 1), // the host is not in the graph
    device("h-tf", "s-tf", "Humidity Bricklet 2.0", 125633), // has a config by now
    device("h-tf", "d-conf", "Humidity Bricklet 2.0", 7, true),
  ];
  const prepared = () => prepareGraph(withLabnodeHost(), FOUND);

  it("adds the devices without a config as sensors linked to the hosts that found them", () => {
    const byId = byIdOf(prepared());
    const temp = byId.get("device:d-temp");
    assert.equal(temp.kind, "sensor");
    assert.equal(temp.label, "Temperature Bricklet 2.0");
    assert.equal(temp.unconfigured, true);
    assert.equal(temp.runtime, "tinkerforge");
    assert.equal(temp.ref, null);
    assert.deepEqual(temp.data, {
      subkind: "tinkerforge",
      uid: 125634,
      driver: "Temperature Bricklet 2.0",
      device_uuid: "d-temp",
      started: 1700000000,
    });
    const pid = byId.get("device:d-pid");
    assert.equal(pid.label, "Unknown device");
    assert.equal(pid.data.subkind, "labnode");
    assert.equal(pid.data.uid, 1042);
    assert.equal(byId.has("device:d-gone"), false);
    assert.equal(byId.has("device:s-tf"), false);
    assert.equal(byId.has("device:d-conf"), false);
    assert.equal(byId.get(TF).unconfigured, false);
    const edges = prepared().edges.filter((edge) => edge.target.startsWith("device:"));
    assert.deepEqual(
      edges.map((edge) => edge.id),
      ["runtime:host:h-tf->device:d-temp", "runtime:host:h-tf->device:d-temp", "runtime:host:H-LN->device:d-pid"],
    );
    assert.equal(prepareGraph(withLabnodeHost(), [device("h-tf", "x", "X", null)]).nodes.at(-1).data.uid, null);
  });

  it("keeps only them and the nodes above them, if asked to", () => {
    const filtered = filterGraph(prepared(), { unconfigured: true });
    assert.deepEqual(filtered.nodes.map((node) => node.id).sort(), [
      "device:d-pid",
      "device:d-temp",
      "host:H-LN",
      "host:h-tf",
      KRAKEN,
    ]);
    assert.deepEqual(filtered.edges.map((edge) => edge.id).sort(), [
      "runtime:host:H-LN->device:d-pid",
      "runtime:host:h-tf->device:d-temp",
      "runtime:host:h-tf->device:d-temp",
      `serves:${KRAKEN}->host:h-tf`,
    ]);
    assert.deepEqual(filterGraph(prepareGraph(graph(), DEVICES), { unconfigured: true }), { nodes: [], edges: [] });
  });

  it("drops them, if asked to", () => {
    const all = prepared();
    const filtered = filterGraph(all, { hideUnconfigured: true });
    assert.equal(
      filtered.nodes.some((node) => node.unconfigured),
      false,
    );
    assert.equal(filtered.nodes.length, all.nodes.filter((node) => !node.unconfigured).length);
    assert.equal(
      filtered.edges.some((edge) => edge.target.startsWith("device:")),
      false,
    );
  });

  it("renders them with a dashed outline, the UID and a hover text", () => {
    const byId = byIdOf(prepared());
    const temp = byId.get("device:d-temp");
    assert.equal(nodeSubtitle(temp), "UID 125634 (Dm7)");
    assert.equal(nodeSubtitle(byId.get("device:d-pid")), "UID 1042");
    assert.equal(nodeSubtitle({ ...temp, data: { ...temp.data, uid: null } }), "unconfigured");
    assert.equal(
      nodeTitle(temp),
      "Temperature Bricklet 2.0\nUnconfigured: the device was found, but it has no sensor config and sends no data",
    );
    assert.equal(kindLabel(temp), "Unconfigured sensor · Tinkerforge");
    const el = renderNode(temp, { x: 0, y: 0 }, { live: new Map(), onSelect: () => {} });
    assert.ok(el.classList.contains("topo-node--unconfigured"));
    const configured = renderNode(byId.get(TF), { x: 0, y: 0 }, { live: new Map(), onSelect: () => {} });
    assert.equal(configured.classList.contains("topo-node--unconfigured"), false);
  });

  it("shows the device in the panel with a link to create its config for staff", () => {
    const byId = byIdOf(prepared());
    const panel = (id, canEdit) =>
      h(
        "aside",
        {},
        renderPanel(byId.get(id), {
          parents: [byId.get("host:h-tf")],
          channels: [],
          topics: [],
          editRef: null,
          live: new Map(),
          urls: { liveUrl: "/live/", configUrl: "/config/", canEdit: String(canEdit) },
        }),
      );
    const temp = panel("device:d-temp", true);
    assert.equal(temp.querySelector(".alert--note").textContent.startsWith("A host found this device"), true);
    assert.deepEqual(
      [...temp.querySelectorAll(".topo-panel__fields dt")].map((dt) => dt.textContent),
      ["Type", "UID", "Host", "Found"],
    );
    assert.equal(
      temp.querySelector(".topo-panel__actions a").getAttribute("href"),
      "/config/tinkerforge-sensors/new/?uid=125634",
    );
    assert.equal(
      panel("device:d-pid", true).querySelector(".topo-panel__actions a").getAttribute("href"),
      "/config/labnode-sensors/new/?uid=1042&id=d-pid",
    );
    assert.equal(panel("device:d-temp", false).querySelector(".topo-panel__actions a"), null);
    const bare = { ...byId.get("device:d-pid"), data: { ...byId.get("device:d-pid").data, uid: null, started: null } };
    assert.deepEqual(
      panelFields(bare, []).map((field) => field.querySelector("dt").textContent),
      ["Type", "Host"],
    );
    assert.equal(panelFields(bare, [])[0].querySelector("dd").textContent, "–");
  });
});

describe("topology layout", () => {
  const leaf = (id, column) => ({ id, column, children: [] });

  it("puts parents level with their first child, column by column", () => {
    const tree = {
      id: "k",
      column: 0,
      children: [{ id: "h", column: 1, children: [{ id: "s", column: 2, children: [leaf("c1", 3), leaf("c2", 3)] }] }],
    };
    const { positions, width, height, columns } = layoutForest([tree]);
    assert.deepEqual(positions.c1, { x: COLUMNS[3].x, y: 56, width: COLUMNS[3].width, height: 40, column: 3 });
    assert.equal(positions.c2.y, 56 + 40 + 20);
    assert.equal(width, COLUMNS[3].x + COLUMNS[3].width + 24);
    assert.deepEqual(columns, [0, 1, 2, 3]);
    const centre = (pos) => pos.y + pos.height / 2;
    // The trunks only run down: every parent is level with its first child, the subtree moves down to fit the parents
    assert.equal(centre(positions.s), centre(positions.c1));
    assert.equal(centre(positions.h), centre(positions.s));
    assert.equal(centre(positions.k), centre(positions.h));
    assert.deepEqual(
      ["k", "h", "s", "c1", "c2"].map((id) => positions[id].y),
      [44, 44, 48, 56, 116],
    );
    assert.equal(height, 116 + 40 + 24);
  });

  it("moves a subtree down instead of overlapping, and stacks root trees", () => {
    // Two hosts with one channel each: the channels are closer than the host height, so the second host moves down.
    const host = (id) => ({ id, column: 1, children: [{ id: `${id}s`, column: 2, children: [leaf(`${id}c`, 3)] }] });
    const { positions } = layoutForest([{ id: "k", column: 0, children: [host("a"), host("b")] }, leaf("any", 0)]);
    assert.ok(positions.b.y >= positions.a.y + 64 + 20);
    assert.equal(positions.bc.y + 20, positions.bs.y + 28);
    assert.ok(positions.any.y >= positions.bc.y + 40 + 28);
    // The same input always gives the same layout.
    assert.deepEqual(
      layoutForest([{ id: "k", column: 0, children: [host("a"), host("b")] }, leaf("any", 0)]).positions,
      positions,
    );
  });

  it("places leaves below deeper columns and handles an empty forest", () => {
    const { positions, columns, width } = layoutForest([
      { id: "h", column: 1, children: [{ id: "s1", column: 2, children: [leaf("c", 3)] }, leaf("s2", 2)] },
    ]);
    // h is level with s1, s1 with its channel; s2 comes right below the channel of s1
    assert.deepEqual(
      ["h", "s1", "c", "s2"].map((id) => positions[id].y),
      [44, 48, 56, 124],
    );
    assert.deepEqual(columns, [1, 2, 3]);
    assert.equal(width, COLUMNS[3].x + COLUMNS[3].width + 24);
    const empty = layoutForest([], { top: 10, gap: 5, padding: 0 });
    assert.deepEqual(empty, { positions: {}, width: 0, height: 5, columns: [] });
  });

  it("draws orthogonal edges with rounded corners from the right to the left side", () => {
    const a = { x: 0, y: 0, width: 100, height: 40 };
    // Down, to the trunk halfway by default
    assert.equal(
      edgePath(a, { x: 200, y: 100, width: 10, height: 20 }),
      "M100 20 H144 Q150 20 150 26 V104 Q150 110 156 110 H200",
    );
    // Up, on a given trunk, with a given radius
    assert.equal(
      edgePath(a, { x: 200, y: -100, width: 10, height: 20 }, { trunk: 120, radius: 4 }),
      "M100 20 H116 Q120 20 120 16 V-86 Q120 -90 124 -90 H200",
    );
    // Level: a straight line; a trunk on the node: square corners
    assert.equal(edgePath(a, { x: 200, y: 10, width: 10, height: 20 }), "M100 20 H150 V20 H200");
    assert.equal(edgePath(a, { x: 200, y: 100, width: 10, height: 20 }, { trunk: 200 }), "M100 20 H200 V110 H200");
    // The radius is at most half the height
    assert.equal(
      edgePath(a, { x: 200, y: 4, width: 10, height: 20 }),
      "M100 20 H147 Q150 20 150 17 V17 Q150 14 153 14 H200",
    );
    assert.equal(EDGE_RADIUS, 6);
  });

  it("puts the trunk halfway into the gap to the next column", () => {
    assert.equal(trunkX({ x: COLUMNS[0].x, width: COLUMNS[0].width }), (194 + 236) / 2);
    assert.equal(trunkX({ x: COLUMNS[2].x, width: COLUMNS[2].width }), (680 + 732) / 2);
    // The last column has no gap: 24 px to its right
    assert.equal(trunkX({ x: COLUMNS[3].x, width: COLUMNS[3].width }), 982 + 24);
    assert.equal(trunkX({ x: 0, width: 10 }, [{ x: 0 }, { x: 30 }]), 20);
  });

  it("finds the parent of each node in the layout forest", () => {
    assert.deepEqual(
      treeParents([
        { id: "k", children: [{ id: "h", children: [leaf("s1"), leaf("s2")] }] },
        { id: "any", children: [leaf("h2")] },
      ]),
      { h: "k", s1: "h", s2: "h", h2: "any" },
    );
    assert.deepEqual(treeParents([]), {});
  });

  it("routes the edges outside the tree on lanes of their own", () => {
    const at = (column, y) => ({ x: COLUMNS[column].x, y, width: COLUMNS[column].width, height: 40 });
    const positions = {
      h1: at(1, 0),
      h2: at(1, 100),
      h3: at(1, 400),
      h4: at(1, 1000),
      s1: at(2, 0),
      s2: at(2, 200),
      s3: at(2, 300),
      s4: at(2, 500),
    };
    // s1 and s2 are in the tree of h1, s3 of h2, s4 of h3; h2, h3 and h4 also see sensors of other hosts
    const parents = { s1: "h1", s2: "h1", s3: "h2", s4: "h3" };
    const edges = [
      { source: "h1", target: "s1" },
      { source: "h1", target: "s2" },
      { source: "h2", target: "s3" },
      { source: "h2", target: "s1" }, // cross, up from 120 to 20
      { source: "h3", target: "s2" }, // cross, up from 420 to 220
      { source: "h2", target: "s4" }, // cross: h2 spans 20 to 520, and overlaps h3
      { source: "h3", target: "s4" },
      { source: "h4", target: "s1" }, // cross, up from 1020 to 20: overlaps both
      { source: "h1", target: "unknown" }, // not in the tree: not a cross edge
    ];
    positions.unknown = at(2, 600);
    const trunk = trunkX(positions.h1);
    const trunks = edgeTrunks(edges, positions, parents);
    assert.deepEqual(
      trunks.map((entry) => entry.cross),
      [false, false, false, true, true, true, false, true, false],
    );
    // The tree edges share the trunk of the gap; the cross edges of one source share a lane, overlapping sources not.
    // The lanes go by the top of the sources (h2 and h4 at 20, h3 at 220), the shorter one first.
    const step = Math.min(CROSS_OFFSET, Math.floor((COLUMNS[2].x - EDGE_RADIUS - trunk) / 3));
    assert.deepEqual(
      trunks.map((entry) => entry.trunk),
      [trunk, trunk, trunk, trunk + step, trunk + 3 * step, trunk + step, trunk, trunk + 2 * step, trunk],
    );
    assert.equal(step, 6); // 20 px of room for three lanes
    // Sources that do not overlap share the first lane (h2 at 20 to 120, h4 at 320 to 1020), h3 (420 to 520) overlaps h4;
    // two lanes fit at the full offset
    const apart = edgeTrunks(
      [
        { source: "h2", target: "s1" },
        { source: "h3", target: "s4" },
        { source: "h4", target: "s3" },
      ],
      positions,
      { s1: "h1", s4: "h1", s3: "h1" },
    ).map((entry) => entry.trunk);
    assert.deepEqual(apart, [trunk + CROSS_OFFSET, trunk + 2 * CROSS_OFFSET, trunk + CROSS_OFFSET]);
    // Many lanes keep at least 2 px apart; a gap after the last column has room for all
    const many = Object.fromEntries(Array.from({ length: 12 }, (_, index) => [`h${index}`, at(1, 0)]));
    const manyEdges = Object.keys(many).map((source) => ({ source, target: "s1" }));
    const lanes = edgeTrunks(manyEdges, { ...many, s1: at(2, 50) }, { s1: "x" }).map((entry) => entry.trunk - trunk);
    assert.deepEqual(lanes.slice(0, 3), [2, 4, 6]);
    const last = { c: at(3, 0), d: at(3, 100), t: { x: 1100, y: 0, width: 10, height: 40 } };
    assert.deepEqual(
      edgeTrunks(
        [
          { source: "c", target: "t" },
          { source: "d", target: "t" },
        ],
        last,
        { t: "x" },
      ).map((entry) => entry.trunk),
      [982 + 24 + CROSS_OFFSET, 982 + 24 + 2 * CROSS_OFFSET],
    );
  });

  it("computes sparkline points", () => {
    assert.equal(sparklinePoints([1, null, Number.NaN]), null);
    assert.equal(sparklinePoints([0, 1, 2], 100, 10, 0), "0,10 50,5 100,0");
    assert.equal(sparklinePoints([5, 5], 10, 10, 2), "0,8 10,8");
    assert.equal(sparklinePoints([0, 1]), "0,31 300,3");
  });
});

describe("host connections", () => {
  const host = (host_uuid, online, node_id = NODE) => ({
    node_id,
    host_uuid,
    label: "x",
    driver: "tinkerforge2",
    address: "",
    enabled: true,
    online,
    started: 1,
  });
  const OTHER = "0f2c4b6a-2222-4222-8333-944455556666";

  it("combines the states the Kraken nodes published for a host", () => {
    const connections = hostConnections([
      host("H-TF", false),
      host("h-tf", true, OTHER),
      host("h-gpib", false),
      host("h-gpib", false, OTHER),
      host("h-null", null),
      host("h-off", true),
      host("h-off", false, OTHER),
    ]);
    assert.deepEqual(
      [...connections],
      [
        ["host:h-tf", true],
        ["host:h-gpib", false],
        ["host:h-off", true],
      ],
    );
  });

  it("marks the hosts no node is connected to", () => {
    const byId = byIdOf(prepareGraph(graph(), [], [], [host("h-gpib", false), host("h-tf", true)]));
    assert.equal(byId.get("host:h-gpib").online, false);
    assert.equal(byId.get("host:h-tf").online, true);
    assert.equal(byId.get("host:h-null").online, null);
    assert.equal(byId.get(KRAKEN).online, null);
    assert.equal(byIdOf(prepareGraph(graph())).get("host:h-tf").online, null);
  });
});

describe("topology rendering", () => {
  const prepared = prepareGraph(graph(), DEVICES);
  const byId = byIdOf(prepared);
  const node = (id) => byId.get(id);
  const pos = { x: 10, y: 20, width: 100, height: 40 };

  it("collects warnings", () => {
    assert.deepEqual(nodeWarnings(node("kraken:any")), ["Unassigned: every running Kraken node will serve this host"]);
    assert.deepEqual(nodeWarnings(node("sensor:tinkerforge:s-bad")), [
      "Invalid: the document failed schema validation",
    ]);
    assert.deepEqual(nodeWarnings(node("channel:lab/dmm")), [
      "Conflict: 2 publishers share this topic: HP 3458A DMM, Lost DMM",
    ]);
    assert.deepEqual(nodeWarnings(node(LN)), ["No Labnode host: no host can discover this sensor"]);
    assert.deepEqual(nodeWarnings(node(DMM)), []);
    assert.deepEqual(node("channel:lab/humidity").publisherNames, ["Humidity bricklet (sid 0)"]);
    assert.equal(node(DMM).publisherNames, null);
  });

  it("builds hover texts", () => {
    assert.equal(nodeTitle(node(TF)), "Tinkerforge · matched by UID at runtime");
    assert.equal(nodeTitle(node(LN)), "Disabled · Labnode, matched by UID at runtime · not found by any host");
    assert.equal(
      nodeTitle(node("sensor:tinkerforge:s-bad")),
      "Tinkerforge · matched by UID at runtime · not found by any host",
    );
    assert.equal(nodeTitle(node("host:h-off")), "Disabled");
    assert.equal(
      nodeTitle({ ...node("host:h-off"), online: false }),
      "Disabled · Offline: no Kraken node is connected to this host",
    );
    assert.equal(
      nodeTitle({ ...node("host:h-tf"), online: false }),
      "Offline: no Kraken node is connected to this host",
    );
    assert.equal(nodeTitle(node("sensor:generic:s-old")), "Disabled: it depends on a disabled entry");
    assert.equal(nodeTitle(node("orphans")), "Missing host: these sensors reference a host that does not exist");
    assert.equal(
      nodeTitle(node("sensor:generic:s-orphan")),
      "Disabled: it depends on a disabled entry · Missing host: the configured host does not exist",
    );
    assert.equal(nodeTitle(node(DMM)), "HP 3458A DMM");
    // Where the host count of a Kraken node comes from; "Any node" has none
    assert.equal(hostCountTitle({ ...node(KRAKEN), reportedHosts: 3 }), "Serves 3 hosts, as reported by the node");
    assert.equal(
      hostCountTitle(node(KRAKEN)),
      "2 hosts configured: the node reports the hosts it serves while it is online",
    );
    assert.equal(
      nodeTitle(node(KRAKEN)),
      `Kraken ${NODE}\nOffline: never seen on MQTT\n${NODE}\n2 hosts configured: the node reports the hosts it serves while it is online`,
    );
    assert.equal(nodeTitle(node("kraken:any")), "Any node (unassigned)");
  });

  it("builds subtitles", () => {
    assert.equal(nodeSubtitle(node("kraken:any")), "unassigned hosts");
    // Not running: the hosts assigned to it
    assert.equal(nodeSubtitle(node(KRAKEN)), "2 hosts configured");
    assert.equal(nodeSubtitle({ ...node(KRAKEN), hostCount: 0, mqttOnly: true }), "0 hosts configured · MQTT only");
    assert.equal(nodeSubtitle({ ...node(KRAKEN), hostCount: 1 }), "1 host configured");
    // Running: the hosts it reports, whatever is configured
    assert.equal(nodeSubtitle({ ...node(KRAKEN), reportedHosts: 3 }), "3 hosts");
    assert.equal(nodeSubtitle({ ...node(KRAKEN), reportedHosts: 0 }), "0 hosts");
    assert.equal(
      nodeSubtitle({ ...node(KRAKEN), hostCount: 0, reportedHosts: 1, mqttOnly: true }),
      "1 host · MQTT only",
    );
    assert.equal(nodeSubtitle(node("host:h-gpib")), "192.168.1.40:1234 · pad 22");
    assert.equal(nodeSubtitle(node("host:h-tf")), "192.168.1.60:4223");
    assert.equal(nodeSubtitle({ ...node("host:h-tf"), online: false }), "192.168.1.60:4223");
    assert.equal(nodeSubtitle({ ...node("host:h-gpib"), online: true }), "192.168.1.40:1234 · pad 22");
    assert.equal(nodeSubtitle(node("host:h-null")), "generic_ethernet");
    const ipv6 = { ...node("host:h-tf"), data: { ...node("host:h-tf").data, hostname: "2001:db8::1" } };
    assert.equal(nodeSubtitle(ipv6), "[2001:db8::1]:4223");
    const address = panelFields(ipv6, []).find((el) => el.querySelector("dt").textContent === "Address");
    assert.equal(address.querySelector("dd").textContent, "[2001:db8::1]:4223");
    assert.equal(onlineState(node("kraken:any")), null);
    // A Kraken node that never published its status is offline, one with an unknown state has no state
    assert.equal(onlineState(node(KRAKEN)), false);
    assert.equal(onlineState({ ...node(KRAKEN), unseen: false }), null);
    assert.equal(onlineState({ ...node(KRAKEN), status: { label: "Lab 1" } }), null);
    assert.equal(onlineState({ ...node(KRAKEN), status: { online: true } }), true);
    assert.equal(onlineState({ ...node(KRAKEN), status: { online: false } }), false);
    assert.equal(onlineState(node("host:h-tf")), null);
    assert.equal(onlineState({ ...node("host:h-tf"), online: false }), false);
    assert.equal(nodeSubtitle({ ...node("host:h-null"), data: { hostname: null } }), "");
    assert.equal(nodeSubtitle({ ...node("host:h-null"), data: {} }), "");
    assert.equal(nodeSubtitle(node("orphans")), "host not found");
    assert.equal(nodeSubtitle(node(TF)), "UID 125633 (Dm6) · 2 ch");
    assert.equal(nodeSubtitle(node(LN)), "UID 3 · labnode");
    assert.equal(nodeSubtitle(node(DMM)), "generic · hp3458a");
    assert.equal(nodeSubtitle(node("sensor:generic:s-old")), "generic · –");
  });

  it("renders channel values", () => {
    const live = liveMap([
      { topic: "lab/temp", value: 22.41, unit: "°C" },
      { topic: "lab/humidity", value: 41.2, unit: null },
      { topic: "lab/old", value: 1, unit: null },
    ]);
    assert.equal(renderChannelValue(node("channel:lab/temp"), live).textContent, "22.41 °C");
    assert.equal(renderChannelValue(node("channel:lab/humidity"), live).textContent, "41.2 %");
    assert.equal(renderChannelValue(node("channel:lab/old"), live).textContent, "1");
    const none = renderChannelValue(node("channel:lab/dmm"), live);
    assert.equal(none.textContent, "no data");
    assert.match(none.className, /topo-node__value--none/);
    assert.equal(channelValueText(node("channel:lab/temp"), live), "22.41 °C");
    assert.equal(channelValueText(node("channel:lab/humidity"), live), "41.2 %");
    assert.equal(channelValueText(node("channel:lab/old"), live), "1");
    assert.equal(channelValueText(node("channel:lab/dmm"), live), "no data");
    // Engineering notation from 1000 up and from 0.001 down, like the live plots
    const big = liveMap([
      { topic: "lab/temp", value: 384229351241128, unit: "Hz" },
      { topic: "lab/humidity", value: 0.000244, unit: null },
    ]);
    assert.equal(renderChannelValue(node("channel:lab/temp"), big).textContent, "384.229e12 Hz");
    assert.equal(channelValueText(node("channel:lab/humidity"), big), "244e-6 %");
  });

  it("shows the last cached value however old it is, with its age in the tooltip", () => {
    assert.equal(formatAge(100, 100.5), "just now");
    assert.equal(formatAge(100, 99), "just now");
    assert.equal(formatAge(100, 142), "42 s ago");
    assert.equal(formatAge(0, 150), "2 min ago");
    assert.equal(formatAge(0, 3 * 3600 + 59), "3 h ago");
    assert.equal(formatAge(0, 2 * 86400), "2 d ago");
    const NOW = 1_800_000_000;
    const live = liveMap([
      { topic: "lab/temp", value: 22.41, unit: "°C", timestamp: NOW - 3 * 3600 },
      { topic: "lab/humidity", value: null, unit: "%", timestamp: NOW - 5 },
      { topic: "lab/old", value: 1 },
    ]);
    const stale = renderChannelValue(node("channel:lab/temp"), live, NOW);
    assert.equal(stale.textContent, "22.41 °C");
    assert.equal(stale.title, "Last value 3 h ago");
    assert.equal(stale.classList.contains("topo-node__value--none"), false);
    // A NaN gap (null) is data too
    const gap = renderChannelValue(node("channel:lab/humidity"), live, NOW);
    assert.equal(gap.textContent, "–");
    assert.equal(gap.classList.contains("topo-node__value--none"), false);
    assert.equal(channelValueText(node("channel:lab/humidity"), live), "–");
    assert.equal(channelValueTitle(node("channel:lab/humidity"), live, NOW), "Last value 5 s ago");
    assert.equal(channelValueTitle(node("channel:lab/temp"), live), null);
    assert.equal(channelValueTitle(node("channel:lab/old"), live, NOW), null);
    assert.equal(channelValueTitle(node("channel:lab/dmm"), live, NOW), null);
    assert.equal(renderChannelValue(node("channel:lab/old"), live, NOW).hasAttribute("title"), false);
    const pill = renderNode(node("channel:lab/temp"), pos, { live, onSelect: () => {}, now: NOW });
    assert.equal(pill.querySelector(".topo-node__value").title, "Last value 3 h ago");
  });

  it("renders nodes as positioned buttons with corner icons", () => {
    let selected = null;
    const live = new Map();
    const tf = renderNode(node(TF), pos, { live, onSelect: (id) => (selected = id) });
    assert.equal(tf.tagName, "BUTTON");
    assert.equal(tf.type, "button");
    assert.equal(tf.style.left, "10px");
    assert.equal(tf.style.height, "40px");
    assert.equal(tf.hasAttribute("style"), true); // set through CSSOM, which the CSP allows
    assert.ok(tf.querySelector(".topo-node__corner--runtime .icon--runtime"));
    assert.match(tf.className, /topo-node--cornered/);
    assert.equal(tf.querySelector(".topo-node__sub").textContent, "UID 125633 (Dm6) · 2 ch");
    tf.dispatchEvent(new Event("click"));
    assert.equal(selected, TF);

    const ln = renderNode(node(LN), pos, { live, onSelect: () => {} });
    assert.match(ln.className, /topo-node--disabled/);
    assert.ok(ln.querySelector(".topo-node__corner--disabled .icon--cross"));
    assert.equal(ln.querySelector(".icon--runtime"), null);
    assert.ok(ln.querySelector(".warning-icon"));

    const any = renderNode(node("kraken:any"), pos, { live, onSelect: () => {} });
    assert.match(any.className, /topo-node--virtual/);
    assert.equal(
      any.querySelector(".warning-icon").title,
      "Unassigned: every running Kraken node will serve this host",
    );
    assert.equal(any.querySelector(".topo-node__sub").classList.contains("mono"), false);
    assert.equal(any.querySelector(".topo-node__corner"), null);
    assert.equal(any.textContent.includes("a4777632"), false);

    const orphans = renderNode(node("orphans"), pos, { live, onSelect: () => {} });
    assert.equal(orphans.classList.contains("topo-node--disabled"), false);
    assert.equal(orphans.querySelector(".topo-node__corner"), null);

    const dmm = renderNode(node("channel:lab/dmm"), pos, { live, onSelect: () => {} });
    assert.ok(dmm.querySelector(".topo-node__topic .warning-icon"));
    assert.equal(dmm.querySelector(".topo-node__value").textContent, "no data");
    const pid = renderNode(node("channel:lab/pid"), pos, { live, onSelect: () => {} });
    assert.match(pid.className, /topo-node--disabled/);
    assert.equal(pid.querySelector(".topo-node__corner"), null);
  });

  it("renders edges, live state, labels, legend and tiles", () => {
    const live = liveMap([
      { topic: "lab/temp", value: 1 },
      { topic: "lab/pid", value: 1 },
    ]);
    const edges = [
      { id: "a", source: TF, target: "channel:lab/temp", kind: "publishes" },
      { id: "b", source: LN, target: "channel:lab/pid", kind: "publishes" },
      { id: "c", source: "host:h-tf", target: TF, kind: "runtime" },
      { id: "d", source: TF, target: "channel:lab/humidity", kind: "publishes" },
    ];
    assert.equal(isLiveEdge(edges[0], byId, live), true);
    assert.equal(isLiveEdge(edges[1], byId, live), false);
    assert.equal(isLiveEdge(edges[2], byId, live), false);
    assert.equal(isLiveEdge(edges[3], byId, live), false);
    const positions = Object.fromEntries(
      [TF, LN, "host:h-tf", "channel:lab/temp", "channel:lab/pid", "channel:lab/humidity"].map((id) => [id, pos]),
    );
    const svg = renderEdges(edges, positions, { width: 300, height: 200 }, { byId, live });
    assert.equal(svg.getAttribute("width"), "300");
    const paths = [...svg.children];
    assert.equal(paths.length, 4);
    assert.match(paths[0].getAttribute("class"), /topo-edge--live/);
    assert.match(paths[2].getAttribute("class"), /topo-edge--runtime/);
    assert.equal(paths[0].getAttribute("d"), "M110 40 H67 V40 H10");
    assert.equal(svg.querySelectorAll(".topo-edge--cross").length, 0);
    // The live edges are moved to the end, so that they are drawn on top of a shared trunk
    raiseLiveEdges(svg);
    assert.deepEqual(
      [...svg.children].map((path) => path.dataset.target),
      ["channel:lab/pid", TF, "channel:lab/humidity", "channel:lab/temp"],
    );
    // An edge to a node whose tree parent is another node is dashed, on a trunk of its own
    const at = (column, y) => ({ x: COLUMNS[column].x, y, width: COLUMNS[column].width, height: 40 });
    const crossSvg = renderEdges(
      edges.slice(0, 2),
      { [TF]: at(2, 0), [LN]: at(2, 100), "channel:lab/temp": at(3, 0), "channel:lab/pid": at(3, 100) },
      { width: 300, height: 200 },
      { byId, live, parents: { "channel:lab/temp": TF, "channel:lab/pid": TF } },
    );
    assert.deepEqual(
      [...crossSvg.children].map((path) => [path.classList.contains("topo-edge--cross"), path.getAttribute("d")]),
      [
        [false, "M680 20 H706 V20 H732"],
        [true, `M680 120 H${706 + CROSS_OFFSET} V120 H732`],
      ],
    );
    assert.deepEqual(
      renderColumnLabels([0, 3]).map((el) => [el.textContent, el.style.left]),
      [
        ["Kraken nodes", "24px"],
        ["Channels (MQTT topic)", `${COLUMNS[3].x}px`],
      ],
    );
    const legend = renderLegend();
    assert.equal(legend.textContent, "Kraken nodeHostSensorChannelDisabledUnconfigured");
    assert.ok(legend.querySelector(".topo-legend__swatch--disabled"));
    assert.equal(statTile("Hosts", "3").className, "stat");
    assert.equal(statTile("Receiving data", "1 / 2", true).className, "stat stat--accent");
    // The number drawn, with the hidden ones in small muted text
    const value = statTile("Hosts", "").querySelector(".stat__value");
    showCount(value, { drawn: 3, hidden: 2 });
    assert.equal(value.textContent, "3 (+2 hidden)");
    assert.equal(value.querySelector(".stat__hidden").textContent, "(+2 hidden)");
    showCount(value, { drawn: 5, hidden: 0 });
    assert.equal(value.textContent, "5");
    assert.equal(value.children.length, 0);
  });

  it("renders sparklines", () => {
    assert.equal(renderSparkline([1]).textContent, "Too few points for a trend");
    assert.equal(renderSparkline([]).textContent, "No data");
    const svg = renderSparkline([1, 2, 3]);
    assert.equal(svg.querySelector("polyline").getAttribute("points"), "0,31 150,17 300,3");
  });

  it("labels kinds", () => {
    assert.equal(kindLabel(node(KRAKEN)), "Kraken node");
    assert.equal(kindLabel(node("host:h-gpib")), "Host · prologix_gpib");
    assert.equal(kindLabel({ ...node("host:h-gpib"), data: {} }), "Host · unknown driver");
    assert.equal(kindLabel(node("orphans")), "Missing host");
    assert.equal(kindLabel(node(TF)), "Sensor · Tinkerforge");
    assert.equal(kindLabel(node(DMM)), "Sensor · Generic");
    assert.equal(kindLabel(node("channel:lab/temp")), "Channel (MQTT topic)");
  });

  it("lists the key fields", () => {
    const fields = (id, parents = []) =>
      Object.fromEntries(
        panelFields(node(id), parents).map((el) => [
          el.querySelector("dt").textContent,
          el.querySelector("dd").textContent,
        ]),
      );
    assert.deepEqual(fields(KRAKEN), {
      UUID: "a4777632-3de5-4682-a0a7-3f86d879c74d",
      State: "Offline: never seen on MQTT",
      "Hosts configured": "2",
    });
    const unknown = panelFields({ ...node(KRAKEN), unseen: false }, []).map((el) => el.querySelector("dt").textContent);
    assert.deepEqual(unknown, ["UUID", "Hosts configured"]);
    assert.deepEqual(fields("kraken:any"), { UUID: "Any (unassigned)", "Hosts configured": "2" });
    assert.deepEqual(fields("host:h-gpib"), {
      Address: "192.168.1.40:1234",
      Driver: "prologix_gpib",
      "PAD / SAD": "22 / 0",
      "Kraken node": "a4777632-3de5-4682-a0a7-3f86d879c74d",
      Enabled: "Yes",
      Modified: "…",
      UUID: "h-gpib",
    });
    assert.deepEqual(fields("host:h-off"), {
      Address: "10.0.0.5:5025",
      Driver: "generic_ethernet",
      "Kraken node": "Any (unassigned)",
      Enabled: "No",
      Modified: "…",
      UUID: "h-off",
    });
    // The daemon stores "any node" as the zero UUID, which is no node to look up
    const zero = { ...node("host:h-off"), data: { ...node("host:h-off").data, node_id: ZERO_UUID } };
    assert.equal(panelFields(zero, [])[5].textContent, "Kraken nodeAny (unassigned)");
    assert.equal(fields("host:h-null").Address, "–");
    assert.equal(panelFields({ ...node("host:h-null"), data: { pad: 1 } }, [])[4].textContent, "Address–");
    // UUIDs have a copy button, "Any (unassigned)" has none
    const copyLabel = (id) => panelFields(node(id), [])[0].querySelector("dt .copy-button")?.title ?? null;
    assert.equal(copyLabel("host:h-gpib"), "Copy UUID");
    assert.equal(copyLabel(TF), "Copy UUID");
    assert.equal(copyLabel(KRAKEN), "Copy UUID");
    assert.equal(copyLabel("kraken:any"), null);
    // UUID and Enabled first, then the driver of a host or the host of a sensor and Modified
    const labels = (id) => panelFields(node(id), []).map((el) => el.querySelector("dt").textContent);
    assert.deepEqual(labels("host:h-gpib"), [
      "UUID",
      "Enabled",
      "Driver",
      "Modified",
      "Address",
      "PAD / SAD",
      "Kraken node",
    ]);
    // The state of a host only if a Kraken node published it (prepareGraph() sets null, other callers may omit it)
    const state = (online) =>
      panelFields({ ...node("host:h-gpib"), online }, [])
        .map((el) => el.textContent)
        .at(-1);
    assert.equal(state(false), "StateOffline");
    assert.equal(state(true), "StateOnline");
    assert.equal(state(undefined), "Kraken nodea4777632-3de5-4682-a0a7-3f86d879c74d");
    assert.deepEqual(labels(TF), ["UUID", "Enabled", "Host", "Modified", "UID"]);
    assert.deepEqual(labels(DMM), ["UUID", "Enabled", "Host", "Modified", "Driver"]);
    assert.equal(fields({ ...node("host:h-gpib") }.id).Driver, "prologix_gpib");
    assert.deepEqual(panelFields(node("orphans"), []), []);
    assert.deepEqual(fields(TF, [node("host:h-tf")]), {
      UID: "125633 (Dm6)",
      Enabled: "Yes",
      Host: "Tinkerforge lab",
      Modified: "…",
      UUID: "s-tf",
    });
    assert.deepEqual(fields(DMM, [node("host:h-gpib")]), {
      Driver: "hp3458a",
      Enabled: "Yes",
      Host: "Prologix GPIB",
      Modified: "…",
      UUID: "s-dmm",
    });
    assert.equal(fields(LN).Enabled, "No");
    assert.equal(fields(LN).Host, "Not found");
    assert.equal(fields("sensor:generic:s-orphan").Host, "–");
    assert.equal(fields("sensor:generic:s-old").Driver, "–");
    assert.deepEqual(fields("channel:lab/temp", [node(TF)]), {
      Unit: "°C",
      Interval: "1 s",
      Enabled: "Yes",
      Publishers: "Humidity bricklet",
    });
    assert.deepEqual(fields("channel:lab/old", [node("sensor:generic:s-old")]), {
      Unit: "–",
      Interval: "–",
      Enabled: "No",
      Publishers: "Old sensor",
    });
    assert.ok(panelFields(node(TF), [])[1].querySelector(".state-icon--enabled"));
  });

  it("shows alerts for problems", () => {
    assert.deepEqual(panelAlerts(node(DMM)), []);
    assert.equal(panelAlerts(node("kraken:any"))[0].className, "alert alert--warning");
    assert.equal(panelAlerts(node("orphans"))[0].className, "alert alert--error");
    assert.match(panelAlerts(node("sensor:generic:s-orphan"))[0].textContent, /does not exist/);
  });

  it("renders the panel with channels and actions", () => {
    const urls = { liveUrl: "/live/", configUrl: "/config/" };
    const live = liveMap([{ topic: "lab/temp", value: 22.41, unit: "°C" }]);
    const channels = [node("channel:lab/humidity"), node("channel:lab/temp")];
    const parts = renderPanel(node(TF), {
      parents: [node("host:h-tf")],
      channels,
      topics: ["lab/humidity", "lab/temp"],
      editRef: node(TF).ref,
      live,
      urls,
    });
    const panel = h("aside", {}, parts);
    assert.equal(panel.querySelector(".topo-panel__kicker").textContent, "Sensor · Tinkerforge");
    assert.equal(panel.querySelector("h2").textContent, "Humidity bricklet");
    assert.equal(panel.querySelector(".topo-panel__description").textContent, "Next to the table");
    assert.deepEqual(
      [...panel.querySelectorAll(".topo-panel__channel-head .mono:first-child")].map((el) => el.textContent),
      ["sid 0 · lab/humidity", "sid 1 · lab/temp"],
    );
    assert.equal(panel.querySelector("[data-value='lab/temp']").textContent, "22.41 °C");
    assert.ok(panel.querySelector("[data-sparkline='lab/humidity']"));
    const [plot, edit] = panel.querySelectorAll(".topo-panel__actions a");
    assert.equal(plot.getAttribute("href"), "/live/?topic=lab%2Fhumidity&topic=lab%2Ftemp");
    assert.equal(plot.textContent, "Plot live data");
    assert.equal(edit.getAttribute("href"), "/config/tinkerforge-sensors/s-tf/");

    const generic = h(
      "aside",
      {},
      renderPanel(node("channel:lab/dmm"), {
        parents: [],
        channels: [node("channel:lab/dmm")],
        topics: ["lab/dmm"],
        editRef: null,
        live,
        urls,
      }),
    );
    assert.equal(generic.querySelector(".topo-panel__channel-head .mono").textContent, "lab/dmm");
    assert.equal(generic.querySelectorAll(".topo-panel__actions a").length, 1);
    assert.equal(generic.querySelector(".topo-panel__description").textContent, "Voltage reference");

    // At most 20 channels are plotted: a Kraken node or a host with more cannot be plotted as a whole
    const twenty = Array.from({ length: 20 }, (_, i) => `rack/ch${i}`);
    const fits = h(
      "aside",
      {},
      renderPanel(node("host:h-tf"), { parents: [], channels: [], topics: twenty, editRef: null, live, urls }),
    );
    assert.equal(fits.querySelector(".topo-panel__actions a.button--primary").textContent, "Plot live data");
    assert.equal(fits.querySelector(".topo-panel__actions [aria-disabled]"), null);
    const many = h(
      "aside",
      {},
      renderPanel(node("host:h-tf"), {
        parents: [],
        channels: [],
        topics: [...twenty, "rack/ch20"],
        editRef: null,
        live,
        urls,
      }),
    );
    const disabled = many.querySelector(".topo-panel__actions .button--primary");
    assert.equal(disabled.tagName, "BUTTON");
    assert.equal(disabled.getAttribute("aria-disabled"), "true");
    assert.equal(disabled.textContent, "Plot live data");
    // The reason is shown on mouseover
    assert.equal(
      disabled.title,
      "21 channels: too many to plot at once (at most 20). Select a host or sensor with fewer channels.",
    );

    const any = h(
      "aside",
      {},
      renderPanel(node("kraken:any"), { parents: [], channels: [], topics: [], editRef: null, live, urls }),
    );
    assert.equal(
      any.querySelector(".topo-panel__description").textContent,
      "Unassigned: every running Kraken node will serve this host",
    );
    assert.equal(any.querySelector(".topo-panel__actions"), null);
    assert.equal(any.querySelector(".topo-panel__channels"), null);
    const orphans = h(
      "aside",
      {},
      renderPanel(node("orphans"), { parents: [], channels: [], topics: [], editRef: null, live, urls }),
    );
    assert.equal(orphans.querySelector("dl"), null);
    const kraken = h(
      "aside",
      {},
      renderPanel(node(KRAKEN), { parents: [], channels: [], topics: [], editRef: null, live, urls }),
    );
    assert.equal(kraken.querySelector(".topo-panel__description"), null);
  });

  it("offers the logs of Kraken nodes only", () => {
    const urls = { liveUrl: "/live/", configUrl: "/config/" };
    const panelOf = (id) =>
      h(
        "aside",
        {},
        renderPanel(node(id), { parents: [], channels: [], topics: [], editRef: null, live: new Map(), urls }),
      );
    const kraken = panelOf(KRAKEN);
    const button = kraken.querySelector(".topo-panel__actions [data-logs]");
    assert.equal(button.textContent, "Show logs");
    assert.equal(button.className, "button");
    assert.equal(button.getAttribute("aria-expanded"), "false");
    assert.equal(button.getAttribute("aria-controls"), LOGS_ID);
    const section = kraken.querySelector(`#${LOGS_ID}`);
    assert.equal(section.hidden, true);
    assert.ok(section.classList.contains("topo-logs"));
    assert.equal(panelOf("kraken:any").querySelector("[data-logs], .topo-logs"), null);
    assert.equal(panelOf("host:h-tf").querySelector("[data-logs], .topo-logs"), null);
    assert.equal(hasNodeLogs(node(KRAKEN)), true);
    assert.equal(hasNodeLogs(node("kraken:any")), false);
    assert.equal(hasNodeLogs({ ...node(KRAKEN), data: { node_id: null } }), false);
    assert.equal(hasNodeLogs(node(TF)), false);
  });

  it("renders the logs of a node per level, the most severe level and the newest entry first", () => {
    const text = (parts) => h("div", {}, parts.filter(Boolean)).textContent;
    const none = { critical: null, error: null, warning: null, info: null, debug: null };
    assert.deepEqual(
      LOG_LEVELS.map(([kind]) => kind),
      ["critical", "error", "warning", "info", "debug"],
    );
    assert.match(text(renderLogs(none, true)), /has not published any logs\. Older versions/);
    assert.match(text(renderLogs(none, false)), /No logs received from this node\. It is offline\.$/);
    assert.match(text(renderLogs({}, null)), /No logs received from this node\.$/);
    for (const logs of [
      { ...none, error: [], warning: [] },
      { error: [], info: [] },
    ]) {
      const ok = h("div", {}, renderLogs(logs, true).filter(Boolean));
      assert.equal(ok.querySelector(".topo-logs__note--ok").textContent, "No errors or warnings");
      assert.ok(ok.querySelector(".topo-logs__note--ok .icon--check"));
      assert.equal(ok.querySelector(".topo-logs__group"), null);
    }
    const entry = (level, message, extra = {}) => ({
      timestamp: 1700000000,
      level,
      logger: "kraken",
      message,
      exception: null,
      ...extra,
    });
    const logs = {
      critical: [entry("CRITICAL", "Crashed")],
      error: [
        entry("ERROR", "First", { logger: "managers", exception: "Traceback (most recent call last):\n  boom" }),
        entry("ERROR", "Second", { timestamp: 1700000060 }),
      ],
      warning: [],
      info: [entry("INFO", "Connected")],
      debug: null,
    };
    const el = h("div", {}, renderLogs(logs, true).filter(Boolean));
    assert.equal(el.querySelector(".topo-logs__title").textContent, "Last log entries");
    // Only the levels with entries
    assert.deepEqual(
      [...el.querySelectorAll(".topo-panel__heading")].map((heading) => heading.textContent),
      ["Critical · 1", "Errors · 2", "Info · 1"],
    );
    assert.equal(el.querySelector(".topo-logs__note--ok"), null);
    assert.equal(el.querySelector(".topo-log--critical .topo-log__message").textContent, "Crashed");
    assert.equal(el.querySelector(".topo-log--info .topo-log__level").textContent, "INFO");
    const errors = [...el.querySelectorAll(".topo-log--error")];
    assert.deepEqual(
      errors.map((item) => item.querySelector(".topo-log__message").textContent),
      ["Second", "First"],
    );
    assert.match(errors[0].querySelector(".topo-log__time").textContent, /^2023-11-1\d \d\d:\d4:20$/);
    assert.equal(errors[0].querySelector("time").getAttribute("datetime"), "2023-11-14T22:14:20.000Z");
    // A timestamp beyond the dates of JavaScript is shown without a time
    const timeless = { ...logs, warning: [entry("WARNING", "Timeless", { timestamp: 1e300 })] };
    const time = h("div", {}, renderLogs(timeless, true).filter(Boolean)).querySelector(".topo-log--warning time");
    assert.equal(time.textContent, "–");
    assert.equal(time.hasAttribute("datetime"), false);
    assert.equal(errors[0].querySelector("details"), null);
    const trace = errors[1].querySelector("details.topo-log__trace");
    assert.equal(trace.open, false);
    assert.equal(trace.querySelector("summary").textContent, "Traceback");
    assert.equal(trace.querySelector("pre").textContent, "Traceback (most recent call last):\n  boom");
    assert.equal(errors[1].querySelector(".topo-log__logger").textContent, "managers");
    assert.equal(el.textContent.includes("offline"), false);
    // Missing fields; an offline node. Info and debug entries alone are no problem.
    const empty = { timestamp: 1700000000, level: "", logger: "", message: "", exception: null };
    const offline = h("div", {}, renderLogs({ ...none, debug: [empty] }, false).filter(Boolean));
    assert.match(offline.querySelector(".topo-logs__note").textContent, /offline\. These are the last logs/);
    assert.equal(offline.querySelector(".topo-logs__note--ok").textContent, "No errors or warnings");
    const debug = offline.querySelector(".topo-log--debug");
    assert.equal(debug.querySelector(".topo-log__level").textContent, "DEBUG");
    assert.equal(debug.querySelector(".topo-log__logger"), null);
    assert.equal(debug.querySelector(".topo-log__message").textContent, "–");
    const warning = h("div", {}, renderLogs({ warning: [empty] }, true).filter(Boolean));
    assert.equal(warning.querySelector(".topo-log--warning .topo-log__level").textContent, "WARNING");
    // An offline node without entries
    assert.doesNotMatch(text(renderLogs({ ...none, error: [] }, false)), /offline/);
  });
});

describe("topology page", () => {
  const URLS = {
    graphUrl: "/g",
    channelsUrl: "/c",
    historyUrl: "/hist",
    devicesUrl: "/dev",
    nodeLogsUrl: "/nodes/00000000-0000-0000-0000-000000000000/logs/",
    liveUrl: "/live/",
    configUrl: "/config/",
    documentUrl: "/doc/",
  };
  const makeRoot = () => h("div", { id: "topology", dataset: URLS }, h("p", {}, "Loading"));
  const LIVE = [
    { topic: "lab/temp", value: 22.41, unit: "°C" },
    { topic: "lab/humidity", value: 41.2, unit: "%" },
  ];

  async function setup(routes = {}, query = "", extra = {}) {
    const { root, ...rest } = start(routes, query, extra);
    return { root, ...rest, controller: await rest.mounted };
  }

  /** Mount without waiting for the graph (it may be retried). */
  function start(routes = {}, query = "", extra = {}) {
    const root = makeRoot();
    const retries = [];
    let live = LIVE;
    let devices = DEVICES;
    const redirects = [];
    const reports = [];
    const allRoutes = {
      "/g": graph(),
      "/c": () => jsonResponse(live),
      "/dev": () => jsonResponse({ nodes: [], devices }),
      "/hist": (url) =>
        url.includes("humidity")
          ? jsonResponse([{ topic: "lab/humidity", timestamps: [1, 2, 3], values: [40, 41, 42] }])
          : jsonResponse([{ topic: "other", values: [1, 2] }]),
      "/doc/tinkerforge-sensors/s-tf/": { id: "s-tf", date_modified: "2026-11-28T14:02:00Z" },
      ...routes,
    };
    const fetchFn = fakeFetch(allRoutes);
    const socket = new FakeLiveSocket();
    // The server pushes the current documents of the API (read from the same routes, not recorded as page requests)
    const server = fakeFetch(allRoutes);
    const push = async () => {
      const streams = { channels: "/c", devices: "/dev" };
      for (const stream of socket.streams) {
        const url = streams[stream] ?? `/nodes/${stream.slice("logs:".length)}/logs/`;
        const response = await server(url).catch(() => null);
        if (response?.ok) {
          await socket.update(stream, JSON.parse(await response.text()));
        }
      }
    };
    const location = Object.assign(fakeLocation("/topology/"), { search: query });
    const history = fakeHistory(location);
    const mounted = mount(root, {
      fetchFn,
      socket,
      setTimeoutFn: (fn, ms) => retries.push({ fn, ms }),
      redirect: () => redirects.push(true),
      report: (state) => reports.push(state),
      location,
      history,
      ...extra,
    });
    return {
      root,
      mounted,
      fetchFn,
      socket,
      push,
      retries,
      redirects,
      reports,
      location,
      history,
      setLive: (value) => (live = value),
      setDevices: (value) => (devices = value),
    };
  }

  const nodeEl = (root, id) => [...root.querySelectorAll(".topo-node")].find((el) => el.dataset.id === id) ?? null;

  it("renders stats, nodes, edges and live values and follows the pushed values", async () => {
    const { root, socket, push, setLive } = await setup();
    assert.equal(root.querySelector("h1").textContent, "Sensor topology");
    assert.equal(root.querySelector("#topology > p"), null);
    const tiles = [...root.querySelectorAll(".stat")].map((tile) => tile.textContent);
    // The disabled entries are hidden by default: the tiles count the nodes drawn and name the hidden ones
    assert.deepEqual(tiles, [
      "Kraken nodes1",
      "Hosts3 (+1 hidden)",
      "Sensors3 (+3 hidden)",
      "Channels3 (+2 hidden)",
      "Receiving data2 / 5",
    ]);
    assert.equal(root.querySelectorAll(".topo-node").length, 11);
    const disabled = root.querySelector(".filters__option input[data-filter=hideDisabled]");
    assert.equal(disabled.checked, true);
    disabled.checked = false;
    disabled.dispatchEvent(new Event("change"));
    assert.equal(root.querySelectorAll(".topo-node").length, 18);
    // Nothing hidden: the tiles show the totals only
    const values = () => [...root.querySelectorAll(".stat__value")].map((value) => value.textContent);
    assert.deepEqual(values(), ["1", "4", "6", "5", "2 / 5"]);
    assert.equal(root.querySelectorAll(".stat__hidden").length, 0);
    assert.equal(root.querySelectorAll(".topo-node--discovery").length, 0);
    assert.equal(root.querySelectorAll(".topo-edges .topo-edge--runtime").length, 1);
    assert.equal(root.querySelectorAll(".topo-edge--live").length, 2);
    assert.equal(nodeEl(root, "channel:lab/temp").querySelector(".topo-node__value").textContent, "22.41 °C");
    assert.equal(nodeEl(root, "channel:lab/dmm").querySelector(".topo-node__value").textContent, "no data");
    const stage = root.querySelector(".topo-stage");
    assert.match(stage.style.width, /^\d+px$/);
    assert.equal(root.querySelectorAll(".topo-column-label").length, 4);
    assert.deepEqual(socket.streams, ["channels", "devices"]);
    assert.equal(root.querySelector(".topo-panel").hidden, true);

    setLive([{ topic: "lab/dmm", value: 9.99987, unit: "V" }]);
    await push();
    assert.equal(nodeEl(root, "channel:lab/temp").querySelector(".topo-node__value").textContent, "no data");
    assert.equal(nodeEl(root, "channel:lab/dmm").querySelector(".topo-node__value").textContent, "9.99987 V");
    assert.equal(root.querySelectorAll(".topo-edge--live").length, 2); // both publishers of the conflicting topic
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "1 / 5");
  });

  it("preselects the node linked by ?collection=&id=", async () => {
    const { root, controller } = await setup({}, "?collection=tinkerforge-sensors&id=s-tf");
    assert.equal(controller.state.selected, TF);
    assert.equal(nodeEl(root, TF).getAttribute("aria-pressed"), "true");
    const other = await setup({}, "?collection=hosts&id=does-not-exist");
    assert.equal(other.controller.state.selected, null);
  });

  it("shows only the branches with a hit of the search, and dims the nodes around the hits", async () => {
    const { root } = await setup();
    const search = root.querySelector(".search-box__input");
    assert.equal(root.querySelector(".search-box .icon--search").getAttribute("aria-hidden"), "true");
    const noMatch = root.querySelector(".topo-no-match");
    const drawn = () => [...root.querySelectorAll(".topo-node")].length;
    const all = drawn();
    search.value = "dm6";
    search.dispatchEvent(new Event("input"));
    assert.equal(nodeEl(root, TF).classList.contains("topo-node--dim"), false);
    assert.equal(nodeEl(root, DMM), null, "a branch without a hit is hidden");
    assert.equal(nodeEl(root, KRAKEN).classList.contains("topo-node--dim"), true, "the path to the hit");
    assert.equal(nodeEl(root, "channel:lab/temp").classList.contains("topo-node--dim"), true, "below the hit");
    assert.ok(root.querySelectorAll(".topo-edge--dim").length > 0);
    assert.ok(drawn() < all);
    assert.equal(noMatch.hidden, true);
    // The tiles count the nodes drawn, the branches without a hit are hidden
    const values = () => [...root.querySelectorAll(".stat__value")].map((value) => value.textContent);
    assert.deepEqual(values(), ["1", "1 (+3 hidden)", "1 (+5 hidden)", "2 (+3 hidden)", "2 / 5"]);
    search.value = "no such node";
    search.dispatchEvent(new Event("input"));
    assert.equal(drawn(), 0);
    assert.equal(noMatch.hidden, false);
    assert.equal(noMatch.textContent, "Nothing matches “no such node”.");
    assert.equal(values()[0], "0 (+1 hidden)");
    search.value = "";
    search.dispatchEvent(new Event("input"));
    assert.equal(drawn(), all);
    assert.deepEqual(values(), ["1", "3 (+1 hidden)", "3 (+3 hidden)", "3 (+2 hidden)", "2 / 5"]);
    // Ctrl+F goes to the search field first, pressed again to the browser's search
    root.ownerDocument.body.append(root);
    const find = () => {
      const event = new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true });
      root.ownerDocument.body.dispatchEvent(event);
      return event.defaultPrevented;
    };
    assert.equal(find(), true);
    assert.equal(root.ownerDocument.activeElement, search);
    assert.equal(find(), false);
    root.remove();
    assert.equal(noMatch.hidden, true);
    assert.equal(root.querySelectorAll(".topo-node--dim, .topo-edge--dim").length, 0);
  });

  it("hides channels and disabled nodes and keeps the selection", async () => {
    const { root, controller } = await setup();
    await controller.select(TF);
    const [channels, disabled] = root.querySelectorAll(".filters__option input");
    channels.checked = false;
    channels.dispatchEvent(new Event("change"));
    assert.equal(root.querySelectorAll(".topo-node--channel").length, 0);
    assert.equal(root.querySelectorAll(".topo-column-label").length, 3);
    assert.ok(nodeEl(root, TF).classList.contains("topo-node--selected"));
    disabled.checked = true;
    disabled.dispatchEvent(new Event("change"));
    assert.equal(root.querySelectorAll(".topo-node--disabled").length, 0);
    assert.equal(nodeEl(root, "orphans"), null);
    channels.checked = true;
    channels.dispatchEvent(new Event("change"));
    assert.equal(nodeEl(root, "channel:lab/pid"), null);
    assert.ok(nodeEl(root, "channel:lab/temp"));
  });

  it("hides the inactive Kraken nodes by default and adds the nodes only seen on MQTT", async () => {
    const MQTT = "0f2c4b6a-1111-4222-8333-944455556666";
    const bench = {
      node_id: MQTT,
      online: true,
      label: "bench-pi",
      hostname: "bench",
      address: null,
      version: "1.0",
      started: 1,
    };
    let nodes = [bench, { ...bench, node_id: "0f2c4b6a-2222-4222-8333-944455556666", label: "spare-pi" }];
    const { root, controller, push } = await setup({ "/dev": () => jsonResponse({ nodes, devices: DEVICES }) });
    const tile = () => root.querySelector(".stat .stat__value");
    const krakenTile = () => tile().textContent;
    // Drawn (+hidden)
    assert.equal(krakenTile(), "1 (+2 hidden)");
    nodes = [bench];
    await push();
    assert.equal(krakenTile(), "1 (+1 hidden)");
    const [, , inactive] = root.querySelectorAll(".filters__option input");
    assert.equal(inactive.checked, true);
    // Each option of the "Filters" dropdown is described below its label
    const description = (option) => option.querySelector(".field__hint").textContent;
    const [channels, disabled] = root.querySelectorAll(".filters__option");
    assert.equal(inactive.closest("label").querySelector(".filters__label").textContent, "Hide inactive nodes");
    assert.equal(description(channels), "Show the channels (MQTT topics) sensors publish to");
    assert.match(description(disabled), /^Hide disabled hosts, sensors and channels, and their entries$/);
    assert.match(
      description(inactive.closest("label")),
      /^Hide Kraken nodes that serve no enabled host and report no host at runtime$/,
    );
    assert.equal(controller.state.hideInactive, true);
    assert.equal(nodeEl(root, `kraken:${MQTT}`), null);
    assert.ok(nodeEl(root, KRAKEN));
    inactive.checked = false;
    inactive.dispatchEvent(new Event("change"));
    assert.equal(krakenTile(), "2");
    const el = nodeEl(root, `kraken:${MQTT}`);
    assert.equal(el.querySelector(".topo-node__label").textContent, "bench-pi");
    assert.equal(el.querySelector(".topo-node__sub").textContent, "0 hosts · MQTT only");
    await controller.select(`kraken:${MQTT}`);
    assert.equal(root.querySelector(".topo-panel__description").textContent, MQTT_ONLY_TEXT);
    // The node is configured now: it is no longer counted twice
    nodes = [{ ...nodes[0], node_id: NODE }];
    await push();
    assert.equal(krakenTile(), "1");
    assert.equal(nodeEl(root, `kraken:${MQTT}`), null);
    // The selected node is gone
    assert.equal(controller.state.selected, null);
    assert.equal(root.querySelector(".topo-panel").hidden, true);
    inactive.checked = true;
    inactive.dispatchEvent(new Event("change"));
    assert.ok(nodeEl(root, KRAKEN));
  });

  it("shows the details of a selected sensor with sparklines and the modified date", async () => {
    const { root, controller, push, setLive } = await setup();
    nodeEl(root, TF).click();
    assert.equal(controller.state.selected, TF);
    assert.equal(nodeEl(root, TF).getAttribute("aria-pressed"), "true");
    assert.equal(nodeEl(root, DMM).getAttribute("aria-pressed"), "false");
    await controller.select(TF);
    const panel = root.querySelector(".topo-panel");
    assert.equal(panel.querySelector("h2").textContent, "Humidity bricklet");
    assert.match(panel.querySelector("[data-field='modified']").textContent, /^2026-11-2\d \d\d:02$/);
    assert.ok(panel.querySelector("[data-sparkline='lab/humidity'] polyline"));
    assert.equal(panel.querySelector("[data-sparkline='lab/temp']").textContent, "No data");
    assert.equal(
      panel.querySelector(".button--primary").getAttribute("href"),
      "/live/?topic=lab%2Fhumidity&topic=lab%2Ftemp",
    );
    assert.equal(
      panel.querySelector(".topo-panel__actions a:last-child").getAttribute("href"),
      "/config/tinkerforge-sensors/s-tf/",
    );
    assert.equal(panel.querySelector("[data-value='lab/temp']").textContent, "22.41 °C");
    setLive([]);
    await push();
    assert.equal(panel.querySelector("[data-value='lab/temp']").textContent, "no data");
  });

  it("shows the panel only while a node is selected; the close button and Escape deselect", async () => {
    const { root, controller } = await setup();
    const panel = root.querySelector(".topo-panel");
    const escape = () =>
      root.ownerDocument.dispatchEvent(new root.ownerDocument.defaultView.KeyboardEvent("keydown", { key: "Escape" }));
    assert.equal(panel.hidden, true);
    escape(); // nothing selected: no change
    assert.equal(panel.hidden, true);
    await controller.select(TF);
    assert.equal(panel.hidden, false);
    assert.equal(panel.firstElementChild.getAttribute("aria-label"), "Close details");
    panel.querySelector(".close-button").click();
    assert.equal(panel.hidden, true);
    assert.equal(controller.state.selected, null);
    assert.equal(nodeEl(root, TF).getAttribute("aria-pressed"), "false");
    await controller.select(DMM);
    root.ownerDocument.dispatchEvent(new root.ownerDocument.defaultView.KeyboardEvent("keydown", { key: "Enter" }));
    assert.equal(panel.hidden, false);
    escape();
    assert.equal(panel.hidden, true);
    assert.equal(controller.state.selected, null);
    controller.stop();
    await controller.select(DMM);
    escape(); // the listener is gone after stop()
    assert.equal(panel.hidden, false);
    // So is the Ctrl+F shortcut of the search field
    root.ownerDocument.body.append(root);
    const find = new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true });
    root.ownerDocument.body.dispatchEvent(find);
    assert.equal(find.defaultPrevented, false);
    root.remove();
  });

  it("puts the filters into a Filters dropdown with the number of changed ones on its button", async () => {
    const { root, controller } = await setup();
    document.body.replaceChildren(root);
    const filters = root.querySelector(".topo-toolbar details.filters");
    const button = filters.querySelector("summary");
    const count = button.querySelector(".filters__count");
    assert.equal(filters.open, false);
    assert.equal(button.textContent, "Filters");
    assert.equal(count.hidden, true);
    assert.equal(root.querySelectorAll(".filters__panel input[type=checkbox]").length, 5);
    // Sorted by their labels
    const labels = [...root.querySelectorAll(".filters__label")].map((el) => el.textContent);
    assert.deepEqual(labels, [...labels].sort());
    assert.deepEqual(labels, [
      "Channels",
      "Hide disabled",
      "Hide inactive nodes",
      "Hide unconfigured",
      "Unconfigured only",
    ]);
    const input = (name) => root.querySelector(`.filters__option input[data-filter=${name}]`);
    const change = (name, checked) => {
      input(name).checked = checked;
      input(name).dispatchEvent(new Event("change"));
    };
    change("channels", false);
    assert.equal(count.hidden, false);
    assert.equal(count.textContent, "1");
    assert.equal(button.title, "1 filter changed");
    // "Unconfigured only" and "Hide unconfigured" (on by default) exclude each other
    assert.equal(input("hideUnconfigured").checked, true);
    change("unconfiguredOnly", true);
    assert.equal(input("hideUnconfigured").checked, false);
    assert.equal(count.textContent, "3");
    assert.equal(button.title, "3 filters changed");
    change("hideUnconfigured", true);
    assert.equal(input("unconfiguredOnly").checked, false);
    assert.equal(count.textContent, "1");
    // Unchecking one leaves the other as it is
    change("hideUnconfigured", false);
    assert.equal(input("unconfiguredOnly").checked, false);
    change("hideUnconfigured", true);
    change("channels", true);
    assert.equal(count.hidden, true);
    assert.equal(button.title, "");
    // A click inside keeps it open, a click outside closes it
    filters.open = true;
    input("hideDisabled").dispatchEvent(new Event("click", { bubbles: true }));
    assert.equal(filters.open, true);
    root.querySelector(".topo-stage").dispatchEvent(new Event("click", { bubbles: true }));
    assert.equal(filters.open, false);
    root.ownerDocument.dispatchEvent(new Event("click"));
    assert.equal(filters.open, false);
    // Escape closes it first and gives the focus back to its button; the selected node stays selected
    controller.select(TF);
    filters.open = true;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    assert.equal(filters.open, false);
    assert.equal(document.activeElement, button);
    assert.equal(controller.state.selected, TF);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    assert.equal(controller.state.selected, null);
    // Stopped: clicks outside no longer reach it
    controller.stop();
    filters.open = true;
    root.querySelector(".topo-stage").dispatchEvent(new Event("click", { bubbles: true }));
    assert.equal(filters.open, true);
    document.body.replaceChildren();
  });

  it("keeps the search and the filters in the URL, without the defaults", async () => {
    const { root, location, history } = await setup({}, "?collection=hosts&id=does-not-exist");
    const search = root.querySelector(".search-box__input");
    const input = (name) => root.querySelector(`.filters__option input[data-filter=${name}]`);
    const change = (name, checked) => {
      input(name).checked = checked;
      input(name).dispatchEvent(new Event("change"));
    };
    search.value = "dm";
    search.dispatchEvent(new Event("input"));
    search.value = "dm6";
    search.dispatchEvent(new Event("input"));
    change("channels", false);
    change("unconfiguredOnly", true);
    // The link parameters stay, no new history entries
    assert.equal(
      location.search,
      "?collection=hosts&id=does-not-exist&search=dm6&channels=0&hideUnconfigured=0&unconfiguredOnly=1",
    );
    assert.equal(history.urls.length, 4);
    search.value = "";
    search.dispatchEvent(new Event("input"));
    change("channels", true);
    change("hideUnconfigured", true);
    assert.equal(location.search, "?collection=hosts&id=does-not-exist");
    assert.equal(history.urls.at(-1), "/topology/?collection=hosts&id=does-not-exist");
  });

  it("restores the search and the filters of the URL after a reload", async () => {
    const { root, controller } = await setup({}, "?search=dm6&channels=0&hideDisabled=0&unconfiguredOnly=1");
    assert.equal(root.querySelector(".search-box__input").value, "dm6");
    const checked = [...root.querySelectorAll(".filters__option input")].map((el) => [el.dataset.filter, el.checked]);
    assert.deepEqual(Object.fromEntries(checked), {
      channels: false,
      hideDisabled: false,
      hideInactive: true,
      hideUnconfigured: false,
      unconfiguredOnly: true,
    });
    assert.equal(root.querySelector(".filters__count").textContent, "4");
    assert.equal(controller.state.query, "dm6");
    assert.equal(root.querySelector(".topo-no-match").hidden, false, "no unconfigured device matches dm6");
    // A linked node hidden by the search of the URL is not selected
    const linked = await setup({}, "?collection=tinkerforge-sensors&id=s-tf&search=no%20such%20node");
    assert.equal(linked.controller.state.selected, null);
    assert.equal(nodeEl(linked.root, TF), null);
  });

  it("reads the search and valid filters from the URL, else the defaults", () => {
    assert.deepEqual(readView(""), { query: "", ...DEFAULT_FILTERS });
    assert.deepEqual(readView("?search=a+b&channels=true&hideDisabled=0&hideInactive=0&hideUnconfigured=x"), {
      ...DEFAULT_FILTERS,
      query: "a b",
      hideDisabled: false,
      hideInactive: false,
    });
    // Of the filters that exclude each other, the changed one wins
    assert.equal(readView("?unconfiguredOnly=1").hideUnconfigured, false);
    assert.equal(readView("?unconfiguredOnly=1&hideUnconfigured=1").hideUnconfigured, false);
    assert.equal(readView("?unconfiguredOnly=0&hideUnconfigured=1").hideUnconfigured, true);
    assert.deepEqual(viewParams({ query: "", ...DEFAULT_FILTERS }), {
      search: null,
      channels: null,
      hideDisabled: null,
      hideInactive: null,
      hideUnconfigured: null,
      unconfiguredOnly: null,
    });
    assert.deepEqual(viewParams({ ...DEFAULT_FILTERS, query: "x", channels: false, hideDisabled: false }), {
      search: "x",
      channels: "0",
      hideDisabled: "0",
      hideInactive: null,
      hideUnconfigured: null,
      unconfiguredOnly: null,
    });
  });

  it("shows only the devices without a config, if asked to", async () => {
    const { root, push, setDevices } = await setup();
    const toggle = root.querySelector(".filters__option input[data-filter=unconfiguredOnly]");
    assert.equal(toggle.checked, false);
    assert.match(
      toggle.parentElement.querySelector(".field__hint").textContent,
      /^Show only discovered devices without a config$/,
    );
    const shown = () => [...root.querySelectorAll(".topo-node")].map((el) => el.dataset.id);
    const noMatch = root.querySelector(".topo-no-match");
    toggle.checked = true;
    toggle.dispatchEvent(new Event("change"));
    assert.deepEqual(shown(), []);
    assert.equal(noMatch.hidden, false);
    assert.equal(noMatch.textContent, "No device without a sensor config was found.");
    setDevices([
      ...DEVICES,
      { ...DEVICES[0], device_uuid: "d-new", driver: "Barometer Bricklet 2.0", uid: 9, configured: false },
    ]);
    await push();
    assert.deepEqual(shown(), [KRAKEN, "host:h-tf", "device:d-new"]);
    assert.equal(noMatch.hidden, true);
    toggle.checked = false;
    toggle.dispatchEvent(new Event("change"));
    assert.ok(shown().includes(TF));
  });

  it("links runtime sensors to the hosts that currently see them and updates the links on every change", async () => {
    const { root, controller, socket, push, setDevices, fetchFn } = await setup();
    const deviceRequests = () => fetchFn.calls.filter((call) => call.url === "/dev").length;
    const loaded = deviceRequests();
    const runtimeEdges = () => root.querySelectorAll(".topo-edges .topo-edge--runtime").length;
    const host = () => root.querySelector(".topo-panel").textContent;
    assert.equal(runtimeEdges(), 1);
    await controller.select(TF);
    assert.match(host(), /HostTinkerforge lab/);
    // The UID now belongs to another sensor config: the device is matched by the id of its config, not by its UID
    setDevices([{ ...DEVICES[0], device_uuid: "s-other" }]);
    await push();
    assert.equal(runtimeEdges(), 0);
    setDevices(DEVICES);
    await push();
    assert.equal(runtimeEdges(), 1);
    // The bricklet was unplugged
    setDevices([]);
    await push();
    assert.equal(runtimeEdges(), 0);
    assert.equal(controller.state.selected, TF);
    assert.match(host(), /HostNot found/);
    assert.match(nodeEl(root, TF).title, /not found by any host/);
    // Unchanged devices do not render the graph again
    const stage = root.querySelector(".topo-node");
    await push();
    assert.equal(root.querySelector(".topo-node"), stage);
    // Plugged in again while nothing is selected
    setDevices(DEVICES);
    controller.state.selected = null;
    await push();
    assert.equal(runtimeEdges(), 1);
    assert.equal(deviceRequests(), loaded, "loaded once, then pushed");
    // No updates after stop()
    controller.stop();
    assert.deepEqual(socket.streams, []);
  });

  it("shows the Kraken nodes by the label, hostname and address they published", async () => {
    const lab1 = {
      node_id: NODE,
      online: true,
      label: "Lab 1",
      hostname: "lab1-pi",
      address: "192.168.1.23",
      version: "5.1.0",
      started: 1,
    };
    let nodes = [lab1];
    const gpib = {
      node_id: NODE,
      host_uuid: "h-gpib",
      label: "Prologix GPIB",
      driver: "prologix_gpib",
      address: "192.168.1.40:1234",
      enabled: true,
      online: true,
      started: 1,
    };
    let hosts = [gpib];
    const { root, controller, push } = await setup({ "/dev": () => jsonResponse({ nodes, hosts, devices: DEVICES }) });
    const kraken = () => nodeEl(root, KRAKEN);
    const panel = () => root.querySelector(".topo-panel").textContent;
    assert.equal(kraken().querySelector(".topo-node__label").textContent, "Lab 1");
    // The node reports one of its two hosts
    assert.equal(kraken().querySelector(".topo-node__sub").textContent, "1 host");
    assert.equal(
      kraken().title,
      `Lab 1\nlab1-pi (192.168.1.23)\nOnline\n${NODE}\nServes 1 host, as reported by the node`,
    );
    assert.equal(matchesQuery(controller.state.byId.get(KRAKEN), "lab1-pi"), true);
    assert.equal(matchesQuery(controller.state.byId.get(KRAKEN), "192.168.1.23"), true);
    await controller.select(KRAKEN);
    assert.match(
      panel(),
      new RegExp(
        `UUID${NODE}StateOnlineHostnamelab1-piAddress192\\.168\\.1\\.23Version5\\.1\\.0Hosts reported1Hosts configured2`,
      ),
    );
    await controller.select("host:h-gpib");
    assert.match(panel(), /Kraken nodeLab 1StateOnline/);
    const host = () => nodeEl(root, "host:h-gpib");
    const dot = (el) => el.querySelector(".topo-node__label > .topo-node__dot")?.className ?? null;
    assert.equal(host().classList.contains("topo-node--offline"), false);
    assert.equal(dot(host()), "topo-node__dot topo-node__dot--online");
    assert.equal(dot(kraken()), "topo-node__dot topo-node__dot--online");
    // The node loses the connection to the host: the graph is rendered again
    hosts = [{ ...gpib, online: false }];
    await push();
    assert.ok(host().classList.contains("topo-node--offline"));
    assert.equal(host().querySelector(".topo-node__sub").textContent, "192.168.1.40:1234 · pad 22");
    assert.equal(dot(host()), "topo-node__dot topo-node__dot--offline");
    assert.match(panel(), /StateOffline/);
    hosts = [];
    // The node stops: the graph is rendered again
    nodes = [{ ...lab1, online: false, address: null }];
    await push();
    // A stopped node reports no hosts: the configured ones are shown
    assert.equal(kraken().querySelector(".topo-node__sub").textContent, "2 hosts configured");
    assert.ok(kraken().classList.contains("topo-node--offline"));
    assert.equal(dot(kraken()), "topo-node__dot topo-node__dot--offline");
    // A host without a published state has no dot
    assert.equal(dot(host()), null);
    await controller.select(KRAKEN);
    assert.match(panel(), /StateOffline.*Address–/);
    // A node that never published its info keeps its id and is offline
    nodes = [];
    await push();
    assert.equal(kraken().querySelector(".topo-node__label").textContent, `Kraken ${NODE}`);
    assert.ok(kraken().classList.contains("topo-node--offline"));
    assert.equal(dot(kraken()), "topo-node__dot topo-node__dot--offline");
    assert.equal(
      kraken().title,
      `Kraken ${NODE}\nOffline: never seen on MQTT\n${NODE}\n2 hosts configured: the node reports the hosts it serves while it is online`,
    );
    assert.match(panel(), new RegExp(`UUID${NODE}StateOffline: never seen on MQTTHosts configured2`));
    controller.stop();
  });

  it("counts the hosts a Kraken node reports and follows the pushed changes", async () => {
    const BENCH = "0f2c4b6a-1111-4222-8333-944455556666";
    const bench = { node_id: BENCH, online: true, label: "bench-pi", hostname: "bench", address: null, started: 1 };
    const served = (host_uuid) => ({ node_id: BENCH, host_uuid, label: host_uuid, online: true, started: 1 });
    // The bench node is not configured for any host: it serves the unassigned ones
    let hosts = [served("h-null")];
    const { root, controller, push } = await setup(
      { "/dev": () => jsonResponse({ nodes: [bench], hosts, devices: DEVICES }) },
      "?hideInactive=0",
    );
    const el = () => nodeEl(root, `kraken:${BENCH}`);
    const panel = () => root.querySelector(".topo-panel").textContent;
    assert.equal(el().querySelector(".topo-node__sub").textContent, "1 host · MQTT only");
    assert.equal(el().title, `bench-pi\nbench\nOnline\n${BENCH}\nServes 1 host, as reported by the node`);
    await controller.select(`kraken:${BENCH}`);
    assert.match(panel(), /Hosts reported1Hosts configured0/);
    // It starts to serve a second host; a host reported twice counts once
    hosts = [served("h-null"), served("h-off"), served("H-OFF")];
    await push();
    assert.equal(el().querySelector(".topo-node__sub").textContent, "2 hosts · MQTT only");
    assert.match(panel(), /Hosts reported2Hosts configured0/);
    // The virtual "Any node" keeps the number of unassigned hosts of the configuration
    await controller.select("kraken:any");
    assert.match(panel(), /UUIDAny \(unassigned\)Hosts configured2/);
    assert.equal(nodeEl(root, "kraken:any").querySelector(".topo-node__sub").textContent, "unassigned hosts");
    controller.stop();
  });

  it("shows a Kraken node that reports hosts with the inactive nodes hidden and follows the pushed changes", async () => {
    const BENCH = "0f2c4b6a-1111-4222-8333-944455556666";
    const bench = { node_id: BENCH, online: true, label: "bench-pi", hostname: "bench", address: null, started: 1 };
    const served = (host_uuid) => ({ node_id: BENCH, host_uuid, label: host_uuid, online: true, started: 1 });
    // The bench node is not configured for any host, but serves the unassigned ones
    let nodes = [bench];
    let hosts = [served("h-null")];
    const { root, controller, push } = await setup({ "/dev": () => jsonResponse({ nodes, hosts, devices: DEVICES }) });
    const el = () => nodeEl(root, `kraken:${BENCH}`);
    const krakenTile = () => root.querySelector(".stat .stat__value").textContent;
    assert.equal(controller.state.hideInactive, true);
    assert.equal(el().querySelector(".topo-node__sub").textContent, "1 host · MQTT only");
    assert.equal(krakenTile(), "2");
    // It reports no host any more: it is hidden again
    hosts = [];
    await push();
    assert.equal(el(), null);
    assert.equal(krakenTile(), "1 (+1 hidden)");
    // It serves a host again
    hosts = [served("h-off")];
    await push();
    assert.ok(el());
    assert.equal(krakenTile(), "2");
    // It stopped: a node that is not running reports no host
    nodes = [{ ...bench, online: false }];
    await push();
    assert.equal(el(), null);
    assert.equal(krakenTile(), "1 (+1 hidden)");
    controller.stop();
  });

  it("shows the Kraken nodes as offline if their status cannot be loaded", async () => {
    const { root, controller } = await setup({ "/dev": () => jsonResponse({ error: "down" }, 503) });
    assert.equal(
      nodeEl(root, KRAKEN).querySelector(".topo-node__dot").className,
      "topo-node__dot topo-node__dot--offline",
    );
    assert.ok(nodeEl(root, KRAKEN).classList.contains("topo-node--offline"));
    controller.stop();
  });

  it("shows the logs of a Kraken node and follows the pushed changes", async () => {
    const lab1 = {
      node_id: NODE,
      online: true,
      label: "Lab 1",
      hostname: "lab1-pi",
      address: null,
      version: "5.1.0",
      started: 1,
    };
    let nodes = [lab1];
    const entry = (message, exception = null) => ({
      timestamp: 1700000000,
      level: "ERROR",
      logger: "managers",
      message,
      exception,
    });
    let logs = { error: [entry("Boom", "Traceback ...")], warning: [] };
    const LOGS = `/nodes/${NODE}/logs/`;
    const { root, controller, socket, push, fetchFn } = await setup({
      "/dev": () => jsonResponse({ nodes, devices: DEVICES }),
      [LOGS]: () => (logs instanceof Error ? jsonResponse({ error: logs.message }, 503) : jsonResponse(logs)),
    });
    const panel = root.querySelector(".topo-panel");
    const button = () => panel.querySelector("[data-logs]");
    const section = () => panel.querySelector(".topo-logs");
    const logCalls = () => fetchFn.calls.filter((call) => call.url === LOGS).length;
    const settle = async () => {
      for (let i = 0; i < 5; i += 1) {
        await tick();
      }
    };
    await controller.select(KRAKEN);
    assert.equal(section().hidden, true);
    button().click();
    assert.equal(button().textContent, "Hide logs");
    assert.equal(button().getAttribute("aria-expanded"), "true");
    assert.equal(section().textContent, "Loading the logs…");
    await settle();
    assert.equal(section().hidden, false);
    assert.equal(section().querySelector(".topo-log__message").textContent, "Boom");
    assert.equal(logCalls(), 1);
    assert.ok(socket.streams.includes(`logs:${NODE}`));
    // The same logs pushed again keep the open traceback
    section().querySelector("details").open = true;
    const shown = section().querySelector(".topo-log");
    await push();
    assert.equal(section().querySelector(".topo-log"), shown);
    // A failing request, e.g. when the panel is drawn again, keeps the logs shown
    logs = new Error("down");
    await controller.select(KRAKEN);
    assert.equal(logCalls(), 2);
    assert.equal(section().querySelector(".topo-log"), shown);
    // New errors are pushed
    logs = { error: [entry("Boom", "Traceback ..."), entry("Again")], warning: [] };
    await push();
    assert.equal(logCalls(), 2, "pushed, not requested");
    assert.deepEqual(
      [...section().querySelectorAll(".topo-log__message")].map((el) => el.textContent),
      ["Again", "Boom"],
    );
    // The panel is drawn again, e.g. the node changed its name: the logs shown are kept, nothing is loading
    const again = section().querySelector(".topo-log");
    const trace = section().querySelector("details");
    trace.open = true;
    nodes = [{ ...lab1, label: "Lab 1a" }];
    const redrawn = push();
    assert.equal(section().querySelector(".topo-log"), again);
    assert.doesNotMatch(section().textContent, /Loading the logs/);
    await redrawn;
    await settle();
    assert.equal(section().querySelector(".topo-log"), again);
    assert.equal(section().querySelector("details"), trace);
    assert.equal(trace.open, true);
    assert.equal(button().textContent, "Hide logs");
    assert.equal(button().getAttribute("aria-expanded"), "true");
    // The node stops: the panel is rendered again with the logs open
    nodes = [{ ...lab1, online: false }];
    await push();
    assert.equal(button().textContent, "Hide logs");
    assert.match(section().textContent, /The node is offline/);
    // Hide the logs
    button().click();
    assert.equal(section().hidden, true);
    assert.equal(section().childElementCount, 0);
    assert.equal(button().textContent, "Show logs");
    assert.equal(button().getAttribute("aria-expanded"), "false");
    assert.equal(controller.state.logs, null);
    assert.ok(!socket.streams.includes(`logs:${NODE}`));
    // The logs are closed when another node is selected
    button().click();
    await settle();
    await controller.select("host:h-tf");
    assert.ok(!socket.streams.includes(`logs:${NODE}`));
    await controller.select(KRAKEN);
    assert.equal(section().hidden, true);
    // No logs, and the error if they cannot be loaded
    logs = { critical: null, error: null, warning: null, info: null, debug: null };
    button().click();
    await settle();
    assert.match(section().textContent, /No logs received from this node\. It is offline\./);
    button().click();
    logs = new Error("Service unavailable");
    button().click();
    await settle();
    assert.equal(section().querySelector(".alert--error").textContent, "Could not load the logs: Service unavailable");
    // Pushed logs without the logs section (cannot happen with a real socket, which is unsubscribed)
    const logsUpdate = [...socket.handlers.get(`logs:${NODE}`)][0];
    controller.state.logsKey = null;
    section().remove();
    logsUpdate({ error: [], warning: [] });
    assert.equal(controller.state.logsKey, null);
    controller.stop();
    assert.deepEqual(socket.streams, []);
  });

  it("ignores logs that arrive after the panel changed", async () => {
    const pending = [];
    const LOGS = `/nodes/${NODE}/logs/`;
    const { root, controller } = await setup({ [LOGS]: () => new Promise((resolve) => pending.push(resolve)) });
    const panel = root.querySelector(".topo-panel");
    for (const response of [jsonResponse({ error: [], warning: [] }), jsonResponse({ error: "down" }, 503)]) {
      await controller.select(KRAKEN);
      panel.querySelector("[data-logs]").click();
      await tick();
      const section = panel.querySelector(".topo-logs");
      panel.querySelector(".close-button").click();
      pending.shift()(response);
      await tick();
      assert.equal(section.textContent, "Loading the logs…");
      assert.equal(controller.state.logsKey, null);
    }
    controller.stop();
  });

  it("starts without runtime links if the devices cannot be loaded", async () => {
    const { root } = await setup({ "/dev": () => jsonResponse({ error: "down" }, 503) });
    assert.equal(root.querySelectorAll(".topo-edges .topo-edge--runtime").length, 0);
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "2 / 5");
  });

  it("keeps stale values and updates their age", async () => {
    const T = 1_800_000_000;
    const clock = { ms: T * 1000 };
    const { root, controller, push } = await setup(
      { "/c": () => jsonResponse([{ topic: "lab/temp", value: 22.41, unit: "°C", timestamp: T - 7200 }]) },
      "",
      {
        now: () => clock.ms,
      },
    );
    const pill = () => nodeEl(root, "channel:lab/temp").querySelector(".topo-node__value");
    assert.equal(pill().textContent, "22.41 °C");
    assert.equal(pill().title, "Last value 2 h ago");
    await controller.select(TF);
    const value = root.querySelector(".topo-panel [data-value='lab/temp']");
    assert.equal(value.title, "Last value 2 h ago");
    clock.ms = (T + 86400) * 1000;
    await push();
    assert.equal(pill().textContent, "22.41 °C");
    assert.equal(pill().title, "Last value 1 d ago");
    assert.equal(value.textContent, "22.41 °C");
    assert.equal(value.title, "Last value 1 d ago");
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "1 / 5");
  });

  it("handles failing detail requests and nodes without documents", async () => {
    const { root, controller } = await setup({
      "/hist": () => jsonResponse(undefined, 200),
      "/doc/hosts/h-tf/": () => jsonResponse({ error: "down" }, 503),
    });
    await controller.select("host:h-tf");
    const panel = root.querySelector(".topo-panel");
    assert.equal(panel.querySelector("[data-field='modified']").textContent, "–");
    assert.equal(
      panel.querySelector(".button--primary").getAttribute("href"),
      "/live/?topic=lab%2Fhumidity&topic=lab%2Ftemp",
    );
    await controller.select("channel:lab/dmm");
    assert.equal(panel.querySelector("[data-sparkline='lab/dmm']").textContent, "No data");
    assert.equal(
      panel.querySelector(".topo-panel__actions a:last-child").getAttribute("href"),
      "/config/generic-sensors/s-dmm/",
    );
    const { root: other, controller: second } = await setup({ "/hist": () => jsonResponse({ error: "x" }, 500) });
    await second.select("channel:lab/temp");
    assert.equal(other.querySelector("[data-sparkline='lab/temp']").textContent, "No data");
    assert.deepEqual(await second.select(KRAKEN), []);
    assert.equal(other.querySelector(".topo-panel .button--primary").textContent, "Plot live data");
    assert.equal(other.querySelector(".topo-panel__kicker").textContent, "Kraken node");
  });

  it("reports the connection state of the live values without redirecting", async () => {
    let status = 500;
    let failure = null;
    const { root, controller, redirects, reports } = await setup({
      "/c": () => (failure ? Promise.reject(failure) : jsonResponse({ error: "x" }, status)),
    });
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "0 / 5");
    assert.deepEqual(reports, ["ok"]);
    failure = new TypeError("Failed to fetch");
    await controller.refresh();
    assert.deepEqual(reports, ["ok", "lost"]);
    failure = null;
    status = 401;
    await controller.refresh();
    assert.deepEqual(reports, ["ok", "lost", "expired"]);
    assert.equal(redirects.length, 0, "the header asks to log in again");
  });

  it("reports a working refresh", async () => {
    const { controller, reports } = await setup();
    await controller.refresh();
    assert.deepEqual(reports, ["ok", "ok"]);
  });

  it("works without a socket, without updates", async () => {
    const { root, push } = await setup({}, "", { socket: null });
    await push();
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "2 / 5");
  });

  it("shows errors and the empty state", async () => {
    const broken = await setup({ "/g": () => jsonResponse("<html>", 500) });
    assert.match(
      broken.root.querySelector(".alert--error").textContent,
      /Could not load the topology: Request failed \(500\)/,
    );

    const expired = await setup({ "/g": () => jsonResponse({ error: "Login required" }, 401) });
    assert.equal(expired.redirects.length, 1);
    assert.equal(expired.root.querySelector(".alert"), null);

    const empty = await setup({ "/g": { nodes: [], edges: [], stats: { hosts: 0, sensors: 0, channels: 0 } } });
    assert.equal(empty.controller, null);
    assert.match(empty.root.querySelector(".topo-empty").textContent, /No hosts or sensors configured yet/);
    assert.equal(empty.root.querySelector(".topo-empty a").getAttribute("href"), "/config/hosts/new/");
  });

  it("formats graph errors", () => {
    assert.equal(
      graphErrorMessage(new ApiError("Down.", 503, null, true)),
      "Down. The topology is shown again as soon as the database is reachable.",
    );
    assert.match(
      graphErrorMessage(new TypeError("Failed to fetch")),
      /connection to the server is lost\. The topology is shown again as soon as the server is reachable/,
    );
    assert.match(graphErrorMessage(new ApiError("Request failed (502)", 502)), /connection to the server is lost/);
    assert.equal(graphErrorMessage(new ApiError("Boom", 500, null, true)), "Could not load the topology: Boom");
    assert.equal(isRetryable(new ApiError("Down.", 503, null, true)), true);
    assert.equal(isRetryable(new ApiError("Boom", 500, null, true)), false);
    assert.equal(isRetryable(new ApiError("Login", 401, null, true)), false);
  });

  const settle = async () => {
    for (let i = 0; i < 10; i += 1) {
      await tick();
    }
  };
  const unavailable = () => jsonResponse({ error: "The configuration database is unavailable." }, 503);

  it("retries the graph while the database or the server is unavailable", async () => {
    let route = unavailable;
    const run = start({ "/g": () => route() });
    document.body.append(run.root);
    try {
      await settle();
      const alert = run.root.querySelector(".alert.alert--error");
      assert.match(
        alert.textContent,
        /database is unavailable\. The topology is shown again as soon as the database is reachable/,
      );
      assert.equal(run.root.querySelector(".topo-toolbar").hidden, true);
      assert.deepEqual(run.socket.streams, []);
      assert.equal(run.retries.length, 1);
      assert.equal(run.retries[0].ms, RETRY_INTERVAL);
      run.retries[0].fn();
      await settle();
      assert.equal(run.retries.length, 2, "one timer at a time");
      assert.equal(run.root.querySelector(".alert"), alert, "the same message is not rebuilt");
      route = () => Promise.reject(new TypeError("Failed to fetch"));
      run.retries[1].fn();
      await settle();
      assert.match(run.root.querySelector(".alert").textContent, /connection to the server is lost/);
      assert.equal(run.root.querySelectorAll(".alert").length, 1);
      assert.deepEqual(run.reports, ["ok", "ok", "lost"]);
      route = () => jsonResponse(graph());
      run.retries[2].fn();
      const controller = await run.mounted;
      assert.ok(controller);
      assert.equal(run.root.querySelector(".alert"), null);
      assert.equal(run.root.querySelector(".topo-toolbar").hidden, false);
      assert.ok(run.root.querySelector(".topo-node"));
      assert.deepEqual(run.socket.streams, ["channels", "devices"], "the live values are pushed");
      assert.equal(run.retries.length, 3);
    } finally {
      run.root.remove();
    }
  });

  it("stops retrying when the page is gone", async () => {
    const run = start({ "/g": unavailable });
    await settle();
    run.retries[0].fn(); // the root is not in the document
    assert.equal(await run.mounted, null);
    assert.equal(run.fetchFn.calls.filter((call) => call.url === "/g").length, 1);
  });

  it("reports an expired session instead of redirecting when a retry gets a 401", async () => {
    let route = unavailable;
    const run = start({ "/g": () => route() });
    document.body.append(run.root);
    try {
      await settle();
      route = () => jsonResponse({ error: "Authentication required." }, 401);
      run.retries[0].fn();
      assert.equal(await run.mounted, null);
      assert.deepEqual(run.reports, ["ok", "expired"]);
      assert.equal(run.redirects.length, 0);
      assert.equal(run.retries.length, 1);
    } finally {
      run.root.remove();
    }
  });

  it("names the channels of the devices whose type is known", async () => {
    const schemaOf = (types) => ({
      collections: Object.entries(types).map(([slug, deviceTypes]) => ({ slug, device_types: deviceTypes })),
    });
    const channelTexts = (root) =>
      [...root.querySelectorAll(".topo-panel__channel-head .mono:first-child")].map((el) => el.textContent);
    const mountWith = async (schemaRoute, socket = null) => {
      const root = h("div", { id: "topology", dataset: { ...URLS, schemaUrl: "/schema/" } });
      const fetchFn = fakeFetch({
        "/g": graph(),
        "/c": LIVE,
        "/dev": { nodes: [], devices: [{ ...DEVICES[0], uid: 125633, device_type: 283 }] },
        "/schema/": schemaRoute,
        "/doc/tinkerforge-sensors/s-tf/": { id: "s-tf" },
      });
      await mount(root, { fetchFn, socket, query: "?collection=tinkerforge-sensors&id=s-tf" });
      return root;
    };
    const socket = new FakeLiveSocket();
    const root = await mountWith(schemaOf(DEVICE_TYPES), socket);
    assert.deepEqual(channelTexts(root), ["get_humidity (0) · lab/humidity", "(1) · lab/temp"]);
    // The device went offline: the sids are shown
    await socket.update("devices", { nodes: [], devices: [{ ...DEVICES[0], uid: 125633 }] });
    await tick();
    assert.deepEqual(channelTexts(root), ["sid 0 · lab/humidity", "sid 1 · lab/temp"]);
    // Without the device types, too
    const failed = await mountWith(() => jsonResponse({ error: "Down" }, 503));
    assert.deepEqual(channelTexts(failed), ["sid 0 · lab/humidity", "sid 1 · lab/temp"]);
  });

  it("shows the Live line of the configuration under the title and follows the change stream", async () => {
    // The server renders the line with the current state (components/live_line.html)
    const line = h("p", {
      id: "live-line",
      class: "live-line status-dot status-dot--ok",
      title: LIVE_HINT,
      dataset: { lastAt: "2026-12-15T13:02:00Z", lastUser: "bob" },
    });
    const root = h("div", { id: "topology", dataset: URLS }, line);
    document.body.replaceChildren(root);
    const fetchFn = fakeFetch({ "/g": graph(), "/c": LIVE });
    const socket = new FakeLiveSocket();
    const controller = await mount(root, {
      fetchFn,
      socket,
      setTimeoutFn: () => 0,
      clearTimeoutFn: () => {},
      now: () => Date.parse("2026-12-15T14:30:00Z"),
    });
    const head = root.querySelector(".page-head > div");
    assert.equal(head.querySelector("h1").textContent, "Sensor topology");
    assert.equal(head.querySelector("#live-line"), line, "the line of the server is kept");
    assert.equal(root.querySelector(".page-head__lead"), null);
    const source = changeStream(socket);
    source.emit("status", { live: false, reason: "The change stream is down." });
    assert.equal(line.textContent, "Live updates unavailable");
    assert.equal(line.title, "The change stream is down.");
    assert.ok(line.classList.contains("status-dot--error"));
    source.emit("status", { live: true });
    source.emit("change", {
      op: "update",
      slug: "hosts",
      id: "h1",
      document: {},
      user: "alice",
      time: "2026-12-15T14:02:00Z",
    });
    assert.equal(line.textContent, `Live · last change ${formatDateTime("2026-12-15T14:02:00Z")} by alice`);
    assert.equal(line.title, LIVE_HINT);
    // A change without a time or a user, e.g. made with mongosh
    source.emit("change", { op: "delete", slug: "hosts", id: "h1", document: null });
    assert.equal(
      line.textContent,
      `Live · last change ${formatDateTime("2026-12-15T14:30:00.000Z")} outside the web UI`,
    );
    controller.stop();
    document.body.replaceChildren();
  });

  it("creates the Live line if the server did not render it", async () => {
    const root = h("div", { id: "topology", dataset: URLS });
    const controller = await mount(root, {
      fetchFn: fakeFetch({ "/g": graph(), "/c": LIVE }),
      socket: null,
      setTimeoutFn: () => 0,
      clearTimeoutFn: () => {},
    });
    const line = root.querySelector(".page-head h1 + #live-line");
    assert.equal(line.textContent, "Live");
    controller.stop();
  });

  it("reloads the graph after changes of the configuration, debounced", async () => {
    const delays = [];
    let next = graph();
    const root = h("div", { id: "topology", dataset: URLS });
    const fetchFn = fakeFetch({
      "/g": () => (next ? jsonResponse(next) : jsonResponse({ error: "Down" }, 503)),
      "/c": LIVE,
      "/doc/tinkerforge-sensors/s-tf/": { id: "s-tf" },
    });
    const cleared = [];
    const socket = new FakeLiveSocket();
    const controller = await mount(root, {
      fetchFn,
      socket,
      setTimeoutFn: (fn, ms) => delays.push({ fn, ms }),
      clearTimeoutFn: (id) => cleared.push(id),
      query: "?collection=tinkerforge-sensors&id=s-tf",
    });
    const source = changeStream(socket);
    assert.ok(source.subscribed);
    const graphCalls = () => fetchFn.calls.filter((call) => call.url === "/g").length;
    // A renamed sensor and one more host
    next.nodes.find((node) => node.id === TF).label = "Renamed bricklet";
    const host = { ...next.nodes.find((node) => node.id === "host:h-null"), id: "host:h-new", label: "New host" };
    next.nodes.splice(next.nodes.indexOf(next.nodes.find((node) => node.id === "host:h-null")), 0, host);
    next.edges.push({
      id: "serves:kraken:any->host:h-new",
      source: "kraken:any",
      target: "host:h-new",
      kind: "serves",
    });
    next.stats.hosts = 5;
    source.emit("change", { op: "update", slug: "tinkerforge-sensors", id: "s-tf", document: {} });
    source.emit("change", { op: "update", slug: "tinkerforge-sensors", id: "s-tf", document: {} });
    assert.equal(cleared.length, 1);
    assert.equal(delays.at(-1).ms, RELOAD_DELAY);
    assert.equal(graphCalls(), 1);
    delays.at(-1).fn();
    await tick();
    await tick();
    assert.equal(graphCalls(), 2);
    assert.match(nodeEl(root, TF).textContent, /Renamed bricklet/);
    assert.equal(root.querySelectorAll(".topo-stats").length, 1);
    // The tiles follow the graph: four hosts drawn, the disabled one hidden
    assert.match(root.querySelector(".topo-stats").textContent, /Hosts4 \(\+1 hidden\)/);
    assert.equal(root.querySelector(".stat--accent .stat__value").textContent, "2 / 5");
    assert.equal(controller.state.selected, TF);
    assert.match(root.querySelector(".topo-panel").textContent, /Renamed bricklet/);
    // The selected node is gone
    next = graph();
    next.nodes = next.nodes.filter((node) => node.id !== TF);
    next.edges = next.edges.filter((edge) => edge.source !== TF && edge.target !== TF);
    source.emit("reset", {});
    delays.at(-1).fn();
    await tick();
    await tick();
    assert.equal(controller.state.selected, null);
    assert.equal(root.querySelector(".topo-panel").hidden, true);
    assert.equal(root.querySelector(".topo-panel").childElementCount, 0);
    // A failing reload keeps the graph
    next = null;
    await controller.reloadGraph();
    assert.equal(nodeEl(root, TF), null);
    assert.ok(nodeEl(root, DMM));
    controller.stop();
    assert.equal(source.subscribed, false);
  });

  it("keeps the search when the graph is drawn again after a change", async () => {
    const delays = [];
    const next = graph();
    const root = h("div", { id: "topology", dataset: URLS });
    const fetchFn = fakeFetch({ "/g": () => jsonResponse(next), "/c": LIVE });
    const socket = new FakeLiveSocket();
    const location = fakeLocation("/topology/");
    const controller = await mount(root, {
      fetchFn,
      socket,
      setTimeoutFn: (fn) => delays.push(fn),
      clearTimeoutFn: () => {},
      location,
      history: fakeHistory(location),
    });
    const search = root.querySelector(".search-box__input");
    search.value = "bricklet";
    search.dispatchEvent(new Event("input"));
    assert.ok(nodeEl(root, TF));
    assert.equal(nodeEl(root, DMM), null);
    // The DMM becomes a hit, the humidity bricklet no longer is one
    next.nodes.find((node) => node.id === DMM).label = "DMM bricklet";
    next.nodes.find((node) => node.id === TF).label = "Humidity sensor";
    changeStream(socket).emit("change", { op: "update", slug: "generic-sensors", id: "s-dmm", document: {} });
    delays.at(-1)();
    await tick();
    await tick();
    assert.equal(controller.state.query, "bricklet");
    assert.ok(nodeEl(root, DMM));
    assert.equal(nodeEl(root, DMM).classList.contains("topo-node--dim"), false);
    assert.equal(nodeEl(root, TF), null);
    controller.stop();
  });

  it("raises the edges that became live above the others, also after the pushed values", async () => {
    const { root, controller, socket } = await setup();
    const order = () =>
      [...root.querySelectorAll(".topo-edges .topo-edge")].map((el) => el.classList.contains("topo-edge--live"));
    const liveLast = () => {
      const flags = order();
      return flags.indexOf(true) === -1 || flags.slice(flags.indexOf(true)).every(Boolean);
    };
    assert.ok(order().includes(true));
    assert.ok(liveLast(), "the live edges come after the others");
    await socket.update("channels", [{ topic: "lab/dmm", value: 1, unit: "V" }]);
    assert.ok(order().includes(true));
    assert.ok(liveLast(), "the edges that became live are moved up");
    await socket.update("channels", []);
    assert.equal(order().includes(true), false);
    await socket.update("channels", LIVE);
    assert.ok(liveLast());
    controller.stop();
  });

  describe("focus on the hovered node", () => {
    /** Fake timers: the pending ones by id, run() runs (and removes) them all. */
    const fakeTimers = () => {
      const pending = new Map();
      const cleared = [];
      let nextId = 1;
      return {
        pending,
        cleared,
        setTimeoutFn: (fn, ms) => {
          pending.set(nextId, { fn, ms });
          return nextId++;
        },
        clearTimeoutFn: (id) => {
          cleared.push(id);
          pending.delete(id);
        },
        delays: () => [...pending.values()].map(({ ms }) => ms),
        run: () => {
          const due = [...pending.values()];
          pending.clear();
          for (const { fn } of due) {
            fn();
          }
        },
      };
    };
    const DMM_LINEAGE = [KRAKEN, "host:h-gpib", DMM, "channel:lab/dmm"];
    const faded = (root) => [...root.querySelectorAll(".topo-node--faded")].map((el) => el.dataset.id).sort();
    const notFaded = (root) =>
      [...root.querySelectorAll(".topo-node:not(.topo-node--faded)")].map((el) => el.dataset.id).sort();
    const edgeName = (el) => `${el.dataset.source}>${el.dataset.target}`;
    const focusEdges = (root) => [...root.querySelectorAll(".topo-edges .topo-edge--focus")].map(edgeName).sort();
    const pointer = (type, target, relatedTarget = null) =>
      target.dispatchEvent(new window.MouseEvent(type, { bubbles: true, relatedTarget }));
    const focus = (type, target, relatedTarget = null) =>
      target.dispatchEvent(new window.FocusEvent(type, { bubbles: true, relatedTarget }));
    const assertDmmFocus = (root) => {
      assert.deepEqual(notFaded(root), [...DMM_LINEAGE].sort());
      assert.ok(faded(root).includes(TF));
      assert.deepEqual(
        focusEdges(root),
        [`${KRAKEN}>host:h-gpib`, `host:h-gpib>${DMM}`, `${DMM}>channel:lab/dmm`].sort(),
      );
      const edges = [...root.querySelectorAll(".topo-edges .topo-edge")];
      for (const el of edges) {
        assert.notEqual(el.classList.contains("topo-edge--focus"), el.classList.contains("topo-edge--faded"));
      }
    };
    const assertNoFocus = (root) => {
      assert.equal(root.querySelectorAll(".topo-node--faded, .topo-edge--faded, .topo-edge--focus").length, 0);
    };
    const mountWithTimers = async (query = "") => {
      const timers = fakeTimers();
      const page = await setup({}, query, { setTimeoutFn: timers.setTimeoutFn, clearTimeoutFn: timers.clearTimeoutFn });
      assert.equal(timers.pending.size, 0);
      return { ...page, timers, stage: page.root.querySelector(".topo-stage") };
    };

    it("highlights the lineage of the node the pointer rests on, fades the rest and draws its edges on top", async () => {
      const { root, controller, timers, stage } = await mountWithTimers();
      assertNoFocus(root);
      // Over a child element of the node
      pointer("pointerover", nodeEl(root, DMM).firstElementChild);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.on]);
      assertNoFocus(root);
      assert.equal(controller.state.hovered, null);
      timers.run();
      assert.equal(controller.state.hovered, DMM);
      assertDmmFocus(root);
      // The focused edges come last, the live ones right before them
      const paths = [...root.querySelectorAll(".topo-edges .topo-edge")];
      const focused = paths.map((el) => el.classList.contains("topo-edge--focus"));
      assert.ok(focused.slice(focused.indexOf(true)).every(Boolean));
      const others = paths.filter((el) => !el.classList.contains("topo-edge--focus"));
      const live = others.map((el) => el.classList.contains("topo-edge--live"));
      assert.ok(live.includes(true));
      assert.ok(live.slice(live.indexOf(true)).every(Boolean));
      // Off the nodes: the focus stays until HOVER_DELAY.off has passed
      pointer("pointerout", nodeEl(root, DMM), stage);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.off]);
      assertDmmFocus(root);
      timers.run();
      assert.equal(controller.state.hovered, null);
      assertNoFocus(root);
      // Out of the window (no related target) is off the nodes too
      pointer("pointerover", nodeEl(root, DMM));
      timers.run();
      pointer("pointerout", nodeEl(root, DMM));
      assert.deepEqual(timers.delays(), [HOVER_DELAY.off]);
      timers.run();
      assertNoFocus(root);
      controller.stop();
    });

    it("follows only the last node when the pointer moves on within the delay", async () => {
      const { root, controller, timers } = await mountWithTimers();
      pointer("pointerover", nodeEl(root, TF));
      const first = [...timers.pending.keys()][0];
      pointer("pointerout", nodeEl(root, TF), nodeEl(root, DMM));
      pointer("pointerover", nodeEl(root, DMM));
      assert.ok(timers.cleared.includes(first), "the pending timer is cancelled");
      assert.equal(timers.pending.size, 1);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.on]);
      timers.run();
      assert.equal(controller.state.hovered, DMM);
      assertDmmFocus(root);
      controller.stop();
    });

    it("does not leave a node for one of its child elements or for another node", async () => {
      const { root, controller, timers, stage } = await mountWithTimers();
      const dmm = nodeEl(root, DMM);
      pointer("pointerover", dmm);
      timers.run();
      // Leaving a node for its own child element: no leave, the focus stays on the node
      pointer("pointerout", dmm, dmm.firstElementChild);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.on]);
      timers.run();
      assert.equal(controller.state.hovered, DMM);
      assertDmmFocus(root);
      // Leaving a node for another one: the other one gets the focus after HOVER_DELAY.on, without fading back first
      pointer("pointerout", dmm, nodeEl(root, TF).firstElementChild);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.on]);
      assertDmmFocus(root);
      timers.run();
      assert.equal(controller.state.hovered, TF);
      assert.equal(nodeEl(root, TF).classList.contains("topo-node--faded"), false);
      assert.ok(nodeEl(root, DMM).classList.contains("topo-node--faded"));
      // Moving over empty space of the stage is no node
      pointer("pointerover", stage);
      assert.deepEqual(timers.delays(), [HOVER_DELAY.off]);
      timers.run();
      assertNoFocus(root);
      controller.stop();
    });

    it("keeps the highlighted edges on top when edges become live", async () => {
      const { root, controller, timers, socket } = await mountWithTimers();
      await socket.update("channels", []);
      pointer("pointerover", nodeEl(root, DMM));
      timers.run();
      assertDmmFocus(root);
      await socket.update("channels", LIVE);
      const paths = [...root.querySelectorAll(".topo-edges .topo-edge")];
      const others = paths.filter((el) => !el.classList.contains("topo-edge--focus"));
      assert.ok(
        others.some((el) => el.classList.contains("topo-edge--live")),
        "an edge that is not highlighted is live",
      );
      const focused = paths.map((el) => el.classList.contains("topo-edge--focus"));
      assert.ok(focused.slice(focused.indexOf(true)).every(Boolean), "the highlighted edges stay last");
      controller.stop();
    });

    it("follows the keyboard focus at once, without a timer", async () => {
      const { root, controller, timers, stage } = await mountWithTimers();
      pointer("pointerover", nodeEl(root, TF));
      focus("focusin", nodeEl(root, DMM));
      assert.equal(timers.pending.size, 0, "a pending pointer timer is cancelled");
      assert.equal(controller.state.hovered, DMM);
      assertDmmFocus(root);
      // From one node to the next
      focus("focusout", nodeEl(root, DMM), nodeEl(root, TF));
      assert.equal(controller.state.hovered, TF);
      focus("focusin", nodeEl(root, TF));
      assert.equal(controller.state.hovered, TF);
      // Out of the graph
      focus("focusout", nodeEl(root, TF), stage);
      assert.equal(timers.pending.size, 0);
      assert.equal(controller.state.hovered, null);
      assertNoFocus(root);
      controller.stop();
    });

    it("cancels a pending follow when the page is stopped", async () => {
      const { root, controller, timers } = await mountWithTimers();
      pointer("pointerover", nodeEl(root, DMM));
      const [id] = timers.pending.keys();
      controller.stop();
      assert.ok(timers.cleared.includes(id));
      assert.equal(timers.pending.size, 0);
      assertNoFocus(root);
    });

    it("highlights the selected node when none is hovered, and keeps the focus when the graph is drawn again", async () => {
      const { root, controller, timers } = await mountWithTimers();
      controller.select(DMM);
      assertDmmFocus(root);
      // The hovered node wins over the selected one
      pointer("pointerover", nodeEl(root, TF));
      timers.run();
      assert.equal(nodeEl(root, TF).classList.contains("topo-node--faded"), false);
      assert.ok(nodeEl(root, DMM).classList.contains("topo-node--faded"));
      pointer("pointerout", nodeEl(root, TF), root.querySelector(".topo-stage"));
      timers.run();
      assertDmmFocus(root);
      // Drawn again (another filter): the new elements get the focus too
      focus("focusin", nodeEl(root, DMM));
      const disabled = root.querySelector(".filters__option input[data-filter=hideDisabled]");
      disabled.checked = false;
      disabled.dispatchEvent(new Event("change"));
      assert.ok(nodeEl(root, "sensor:generic:s-orphan"));
      assert.equal(nodeEl(root, DMM).classList.contains("topo-node--faded"), false);
      assert.ok(nodeEl(root, TF).classList.contains("topo-node--faded"));
      // The orphan publishes lab/dmm too: its edge to the channel is not in the lineage of the DMM
      assert.ok(nodeEl(root, "sensor:generic:s-orphan").classList.contains("topo-node--faded"));
      // The hovered node is no longer drawn: the selected one (still drawn) is highlighted, else nothing
      focus("focusin", nodeEl(root, TF));
      const search = root.querySelector(".search-box__input");
      search.value = "dmm";
      search.dispatchEvent(new Event("input"));
      assert.equal(nodeEl(root, TF), null);
      assert.equal(controller.state.hovered, TF);
      assert.equal(nodeEl(root, DMM).classList.contains("topo-node--faded"), false);
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); // deselects it
      assert.equal(controller.state.selected, null);
      assertNoFocus(root);
      controller.stop();
    });
  });

  it("mounts automatically only when the mount element is present", async () => {
    assert.equal(autoMount(undefined), null);
    assert.equal(autoMount({ querySelector: () => null }), null);
    const originalFetch = globalThis.fetch;
    globalThis.fetch = fakeFetch({ "/g": graph(), "/c": [] });
    try {
      const controller = await autoMount({ querySelector: () => makeRoot() });
      assert.ok(controller.state.prepared, "without the socket of a header: no updates");
      controller.stop();
    } finally {
      globalThis.fetch = originalFetch;
    }
    await tick();
  });
});
