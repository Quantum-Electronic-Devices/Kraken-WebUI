/**
 * Pure helpers that turn the graph of GET /api/topology/graph/ (see topology/graph.py) into what the page draws.
 *
 * Discovery groups are not drawn. Tinkerforge and LabNode sensors are matched by UID at runtime: a sensor is only
 * linked (`runtime` edge) to the hosts that currently see it, as published by the Kraken nodes (GET /api/live/devices/,
 * see realtime/presence.py). A sensor no host sees has no host at all.
 *
 * The graph only holds the Kraken nodes a host is assigned to. The nodes that publish their status on MQTT
 * (`nodes/<node_id>/online` and `nodes/<node_id>/info`, GET /api/live/devices/) without a host in the configuration
 * database are added as well: they serve no configured host, so they are inactive unless they report to serve a host
 * while they run (see filterGraph()).
 *
 * The nodes also publish whether they are connected to each host they serve
 * (`nodes/<node_id>/hosts/<host_uuid>/online`, GET /api/live/devices/, `hosts`). A host is shown as offline if no node
 * is connected to it.
 *
 * A Kraken node of the configuration database that never published its status is shown as offline (`unseen`).
 *
 * A running Kraken node also counts the hosts it reports to serve (`nodes/<node_id>/hosts/<host_uuid>/info`), not the
 * hosts the configuration database assigns to it: a node serves the unassigned hosts as well, see reportedHostCounts().
 *
 * The devices a host found without a sensor config (`configured: false`, e.g. a Tinkerforge bricklet or a LabNode that
 * still needs one) are added as sensors (`unconfigured`), linked to the hosts that see them, see unconfiguredDevices().
 */

import { channelLabel, deviceTypeOf } from "../config/channels.js";
import { knownNode } from "../config/nodes.js";
import { base58 } from "../lib/format.js";
import { matchesUuid } from "../lib/search.js";
import { naturalCompare } from "../lib/sort.js";

/** The column of each node kind: Kraken nodes, hosts, sensors, channels. */
const COLUMN_OF_KIND = { kraken: 0, host: 1, orphans: 1, sensor: 2, channel: 3 };

/** The virtual root of the hosts without a Kraken node. */
export const ANY_NODE_ID = "kraken:any";

/** Display names of the drivers whose sensors are matched by UID at runtime. */
export const RUNTIME_DRIVERS = { tinkerforge: "Tinkerforge", labnode: "Labnode" };

/** The description of a Kraken node that is only known from MQTT. */
export const MQTT_ONLY_TEXT = "Seen on MQTT only: no host in the configuration database is assigned to this node";

/** The text of a device without a sensor config. */
export const UNCONFIGURED_TEXT = "Unconfigured: the device was found, but it has no sensor config and sends no data";

/** The key of a device seen by a host: the host node id and the sensor document id, both compared lower-cased. */
const deviceKey = (hostId, sensorId) => `${hostId.toLowerCase()}\n${String(sensorId).toLowerCase()}`;

/**
 * Whether the Kraken nodes are connected to each host, by host node id (lower-cased): true if a node serving it is
 * connected, false if all nodes that published a state are not, missing if none did. `hosts` is the `hosts` list of
 * GET /api/live/devices/: [{host_uuid, online, ...}]; an unassigned host is served by every node.
 */
export function hostConnections(hosts) {
  const connections = new Map();
  for (const host of hosts) {
    const id = `host:${host.host_uuid}`.toLowerCase();
    if (typeof host.online === "boolean") {
      connections.set(id, connections.get(id) === true || host.online);
    }
  }
  return connections;
}

/**
 * The number of distinct hosts each running Kraken node reports to serve, by node id (lower-cased). `hosts` is the
 * `hosts` list of GET /api/live/devices/: [{node_id, host_uuid, online, ...}]. It only holds the hosts of the running
 * nodes, see realtime/presence.py. A host counts whether its transport is connected (`online`) or not: the node serves
 * it either way, and the host shows its own state.
 */
export function reportedHostCounts(hosts) {
  const served = new Map();
  for (const host of hosts) {
    const id = host.node_id.toLowerCase();
    served.set(id, (served.get(id) ?? new Set()).add(host.host_uuid.toLowerCase()));
  }
  return new Map([...served].map(([id, uuids]) => [id, uuids.size]));
}

/**
 * Replace the discovery groups by runtime edges to the hosts that see the sensors and annotate the nodes.
 *
 * `devices` is the `devices` list of GET /api/live/devices/: [{host_uuid, device_uuid, ...}]. Returns {nodes, edges}.
 * Each node gains `order` (its index: the API order, but the Kraken nodes sorted by name), `column`, `runtime` (the
 * driver if it is matched at runtime, else null), `noHosts` (no host can discover it), `notFound` (matched at runtime,
 * but no host sees it), `hostCount` (Kraken nodes only: the hosts the configuration assigns to it), `reportedHosts`
 * (the number of hosts a running Kraken node reports to serve, see reportedHostCounts(); null unless the node is
 * online), `mqttOnly` (Kraken nodes only known from MQTT), `unseen` (Kraken nodes of the configuration database that
 * did not publish their status), `online` (hosts only: true or false if a Kraken node published whether it is
 * connected, see hostConnections(), else null), `publisherNames` (channels: the label of each publishing sensor, with
 * the sid if it has one) and `channelName` (channels: the name of the channel of the first publisher with its sid, e.g.
 * "get_temperature (0)", while the type of its device is known, else null).
 *
 * `mqttNodeIds` are the ids of the Kraken nodes seen on MQTT (see `knownNodeIds()` of config/nodes.js). Those missing
 * from the graph are added as `kraken:<node id>` without hosts. The Kraken nodes are sorted by the name they are shown
 * by, see withMqttNodes(); the other nodes keep the API order. `hosts` is the `hosts` list of GET /api/live/devices/.
 * `deviceTypes` are the `device_types` of the sensor collections by slug (GET /api/config/schema/, see
 * config/channels.js): they name the channels of the devices that are online.
 */
export function prepareGraph(graph, devices = [], mqttNodeIds = [], hosts = [], deviceTypes = {}) {
  const connections = hostConnections(hosts);
  const reported = reportedHostCounts(hosts);
  // A device is published by the id of its sensor config, not by its UID, which can be changed in the device.
  const seen = new Set(devices.map((device) => deviceKey(`host:${device.host_uuid}`, device.device_uuid)));
  const keys = new Map(graph.nodes.map((node) => [node.id, node.ref?.id]));
  const groups = new Map();
  for (const node of graph.nodes) {
    if (node.kind === "discovery") {
      groups.set(node.id, { node, hosts: [] });
    }
  }
  const served = new Map();
  for (const edge of graph.edges) {
    if (edge.kind === "may_discover") {
      groups.get(edge.target).hosts.push(edge.source);
    } else if (edge.kind === "serves") {
      served.set(edge.source, (served.get(edge.source) ?? 0) + 1);
    }
  }
  const edges = [];
  const runtimeGroup = new Map();
  for (const edge of graph.edges) {
    if (edge.kind === "contains") {
      const group = groups.get(edge.source);
      runtimeGroup.set(edge.target, group.node);
      for (const host of group.hosts.filter((id) => seen.has(deviceKey(id, keys.get(edge.target))))) {
        edges.push({ id: `runtime:${host}->${edge.target}`, source: host, target: edge.target, kind: "runtime" });
      }
    } else if (edge.kind !== "may_discover") {
      edges.push(edge);
    }
  }
  const labels = new Map(graph.nodes.map((node) => [node.id, node.label]));
  const sensors = new Map(graph.nodes.map((node) => [node.id, node]));
  /** The name of the channel of a publisher with its sid, while the type of its device is known, else null. */
  const channelName = (publisher) => {
    const sensor = sensors.get(publisher.node);
    const slug = sensor?.ref?.collection;
    const collection = { slug, device_types: deviceTypes[slug] ?? null };
    const type = deviceTypeOf(collection, devices, { uid: sensor?.data?.uid, id: sensor?.ref?.id });
    return type && publisher.sid !== null && publisher.sid !== undefined
      ? channelLabel(publisher.sid, type.channels)
      : null;
  };
  const publisherName = (publisher) => {
    const label = labels.get(publisher.node) ?? publisher.sensor;
    const name = channelName(publisher);
    if (name) {
      return `${label} · ${name}`;
    }
    return publisher.sid === null || publisher.sid === undefined ? label : `${label} (sid ${publisher.sid})`;
  };
  const unconfigured = unconfiguredDevices(devices, graph.nodes);
  edges.push(...unconfigured.edges);
  const nodes = [...withMqttNodes(graph.nodes, mqttNodeIds), ...unconfigured.nodes]
    .filter((node) => node.kind !== "discovery")
    .map((node, order) => {
      const group = runtimeGroup.get(node.id);
      const published = isPublishing(node);
      const status = published ? knownNode(node.data.node_id) : null;
      return {
        ...node,
        label: shownLabel(node),
        status,
        order,
        column: COLUMN_OF_KIND[node.kind],
        runtime: group ? group.data.driver : (node.runtime ?? null),
        noHosts: group ? group.flags.includes("no_hosts") : false,
        notFound: group ? !edges.some((edge) => edge.target === node.id && edge.kind === "runtime") : false,
        hostCount: node.kind === "kraken" ? (served.get(node.id) ?? 0) : null,
        reportedHosts: status?.online === true ? (reported.get(node.data.node_id.toLowerCase()) ?? 0) : null,
        mqttOnly: Boolean(node.mqttOnly),
        unseen: Boolean(published && status === null),
        online: node.kind === "host" ? (connections.get(node.id.toLowerCase()) ?? null) : null,
        publisherNames: node.kind === "channel" ? node.data.publishers.map(publisherName) : null,
        channelName:
          node.kind === "channel" && node.data.publishers.length ? channelName(node.data.publishers[0]) : null,
        unconfigured: Boolean(node.unconfigured),
      };
    });
  return { nodes, edges };
}

/**
 * The devices the hosts found without a sensor config: a sensor node `device:<device uuid>` each, linked (`runtime`
 * edge) to the hosts of the graph that see it. A Tinkerforge device has a uid, a LabNode does not: its config will have
 * the device uuid as its id. Devices whose id is a sensor of the graph are skipped, e.g. right after a config was
 * created for them. Returns {nodes, edges}.
 */
function unconfiguredDevices(devices, graphNodes) {
  const hosts = new Map(graphNodes.filter((node) => node.kind === "host").map((node) => [node.id.toLowerCase(), node]));
  const configured = new Set(graphNodes.map((node) => String(node.ref?.id ?? "").toLowerCase()));
  const byId = new Map();
  const edges = [];
  for (const device of devices) {
    const host = hosts.get(`host:${device.host_uuid}`.toLowerCase());
    const uuid = String(device.device_uuid).toLowerCase();
    if (device.configured !== false || !host || configured.has(uuid)) {
      continue;
    }
    const id = `device:${uuid}`;
    if (!byId.has(id)) {
      // Only Tinkerforge devices and LabNodes are found without a config
      const subkind = host.data.driver === "labnode" ? "labnode" : "tinkerforge";
      byId.set(id, {
        id,
        kind: "sensor",
        label: device.driver || "Unknown device",
        enabled: true,
        invalid: false,
        flags: [],
        data: { subkind, uid: device.uid ?? null, driver: device.driver, device_uuid: uuid, started: device.started },
        ref: null,
        runtime: subkind,
        unconfigured: true,
      });
    }
    const source = host.id; // the host ids of the graph keep their case
    edges.push({ id: `runtime:${source}->${id}`, source, target: id, kind: "runtime" });
  }
  return { nodes: [...byId.values()], edges };
}

/** Whether a node is a Kraken node that can publish its status, i.e. not the virtual "Any node". */
function isPublishing(node) {
  return Boolean(node.kind === "kraken" && node.data?.node_id && !node.data.virtual);
}

/** The label a Kraken node published (see config/nodes.js), or null if there is none. */
function publishedLabel(node) {
  return (isPublishing(node) && knownNode(node.data.node_id)?.label) || null;
}

/** The label a node is shown by: the label a Kraken node published, else the label of the graph. */
function shownLabel(node) {
  return publishedLabel(node) || node.label;
}

/**
 * Compare two Kraken nodes by the name they are shown by: "Any node" (virtual) first, then the nodes with a published
 * label in natural order of it (the id breaks ties), then the others ("Kraken <node id>") by their id.
 */
function compareKraken(a, b) {
  const rank = (node) => (node.data?.virtual ? 0 : publishedLabel(node) ? 1 : 2);
  return (
    rank(a) - rank(b) ||
    (rank(a) === 1 ? naturalCompare(publishedLabel(a), publishedLabel(b)) : 0) ||
    naturalCompare(a.id, b.id)
  );
}

/**
 * The nodes of the graph with a Kraken node for each MQTT node id that is not in the graph, see prepareGraph(). The
 * Kraken nodes, of the graph and from MQTT alike, come first and are sorted by the name they are shown by (see
 * compareKraken()): the graph sorts them by "Kraken <node id>", as it does not know the published labels. The other
 * nodes keep their order.
 */
function withMqttNodes(nodes, mqttNodeIds) {
  const configured = new Set(
    nodes.filter((node) => node.kind === "kraken" && node.data?.node_id).map((node) => node.data.node_id.toLowerCase()),
  );
  const extra = [...new Set(mqttNodeIds.map((id) => id.toLowerCase()))]
    .filter((id) => !configured.has(id))
    .map((id) => ({
      id: `kraken:${id}`,
      kind: "kraken",
      label: `Kraken ${id}`,
      enabled: true,
      invalid: false,
      flags: [],
      data: { node_id: id, virtual: false, description: MQTT_ONLY_TEXT },
      ref: null,
      mqttOnly: true,
    }));
  const kraken = [...nodes.filter((node) => node.kind === "kraken"), ...extra].sort(compareKraken);
  return [...kraken, ...nodes.filter((node) => node.kind !== "kraken")];
}

/** The node kinds counted in the stat tiles of the page. */
const COUNTED_KINDS = ["kraken", "host", "sensor", "channel"];

/**
 * The number of nodes of each counted kind drawn and hidden (by the filters or the search): {kraken: {drawn, hidden},
 * host, sensor, channel}. The virtual "Any node" is not counted; the Kraken nodes only seen on MQTT and the devices
 * found without a sensor config (as sensors) are, unlike in the `stats` of the API. `all` and `visible` are the nodes
 * before filterGraph() and after searchGraph(): drawn + hidden is the number of nodes of the kind in `all`.
 */
export function nodeCounts(all, visible) {
  const count = (nodes) => {
    const counts = Object.fromEntries(COUNTED_KINDS.map((kind) => [kind, 0]));
    for (const node of nodes) {
      if (node.kind in counts && node.id !== ANY_NODE_ID) {
        counts[node.kind] += 1;
      }
    }
    return counts;
  };
  const total = count(all);
  const drawn = count(visible);
  return Object.fromEntries(
    COUNTED_KINDS.map((kind) => [kind, { drawn: drawn[kind], hidden: total[kind] - drawn[kind] }]),
  );
}

/** True if the graph holds nothing worth drawing (no hosts and no sensors). */
export function isEmptyGraph(graph) {
  return graph.stats.hosts === 0 && graph.stats.sensors === 0;
}

/**
 * Drop the channels and/or disabled nodes, and the edges touching them. A Kraken node is inactive if it serves no
 * enabled host, even if disabled hosts are shown, and does not report to serve any host while it runs
 * (`reportedHosts`, see prepareGraph(); e.g. a node that only serves the unassigned hosts, or one only seen on MQTT):
 * it becomes active when it starts to report hosts and inactive again when it stops. The inactive nodes are dropped
 * unless `inactive` is true, with everything that hangs only off them (their hosts, the sensors of those hosts and
 * their channels). A node with another shown parent stays. "Any node" is always dropped if it has no shown host.
 * With `unconfigured`, only the devices without a config and the nodes above them (their hosts and Kraken nodes) are
 * kept; with `hideUnconfigured`, those devices are dropped.
 */
export function filterGraph(
  { nodes, edges },
  { channels = true, disabled = true, inactive = true, unconfigured = false, hideUnconfigured = false } = {},
) {
  const visible = nodes.filter(
    (node) =>
      (channels || node.kind !== "channel") && (disabled || node.enabled) && !(hideUnconfigured && node.unconfigured),
  );
  const ids = new Set(visible.map((node) => node.id));
  const kept = edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target));
  const enabled = new Set(visible.filter((node) => node.enabled).map((node) => node.id));
  const serves = kept.filter((edge) => edge.kind === "serves");
  const serving = new Set(serves.filter((edge) => enabled.has(edge.target)).map((edge) => edge.source));
  const withHosts = new Set(serves.map((edge) => edge.source));
  const active = (node) => serving.has(node.id) || node.reportedHosts > 0;
  // Shown inactive nodes: all but "Any node" without any shown host
  const keep = (node) => active(node) || (inactive && (node.id !== ANY_NODE_ID || withHosts.has(node.id)));
  const dropped = new Set(visible.filter((node) => node.kind === "kraken" && !keep(node)).map((node) => node.id));
  // Drop the nodes whose parents are all dropped, down to the channels
  const parents = new Map();
  for (const edge of kept) {
    parents.set(edge.target, [...(parents.get(edge.target) ?? []), edge.source]);
  }
  for (let changed = dropped.size > 0; changed;) {
    changed = false;
    for (const [id, sources] of parents) {
      if (!dropped.has(id) && sources.every((source) => dropped.has(source))) {
        dropped.add(id);
        changed = true;
      }
    }
  }
  const shown = visible.filter((node) => !dropped.has(node.id));
  const shownEdges = kept.filter((edge) => !dropped.has(edge.source) && !dropped.has(edge.target));
  return unconfigured
    ? withAncestors(shown, shownEdges, (node) => node.unconfigured)
    : { nodes: shown, edges: shownEdges };
}

/** The nodes that match `wanted` and their ancestors, with the edges between them. */
function withAncestors(nodes, edges, wanted) {
  const keep = new Set(nodes.filter(wanted).map((node) => node.id));
  for (let changed = true; changed;) {
    changed = false;
    for (const edge of edges) {
      if (keep.has(edge.target) && !keep.has(edge.source)) {
        keep.add(edge.source);
        changed = true;
      }
    }
  }
  return {
    nodes: nodes.filter((node) => keep.has(node.id)),
    edges: edges.filter((edge) => keep.has(edge.source) && keep.has(edge.target)),
  };
}

/**
 * Build the layout forest: every node is placed under its first parent in tree order, the other edges are only drawn.
 * Roots are the nodes without a visible parent, in API order. Returns [{id, column, children: [...]}, ...].
 */
export function buildForest({ nodes, edges }) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const children = new Map(nodes.map((node) => [node.id, []]));
  const hasParent = new Set();
  for (const edge of edges) {
    children.get(edge.source).push(byId.get(edge.target));
    hasParent.add(edge.target);
  }
  const visited = new Set();
  const visit = (node) => {
    visited.add(node.id);
    const tree = { id: node.id, column: node.column, children: [] };
    for (const child of children.get(node.id).sort((a, b) => a.order - b.order)) {
      if (!visited.has(child.id)) {
        tree.children.push(visit(child));
      }
    }
    return tree;
  };
  return nodes.filter((node) => !hasParent.has(node.id)).map(visit);
}

/** A Tinkerforge UID as "125633 (Dm6)"; other UIDs verbatim. Invalid UIDs are shown as they are. */
export function formatUid(uid, subkind) {
  if (uid === null || uid === undefined) {
    return "–";
  }
  if (subkind === "tinkerforge") {
    try {
      return `${uid} (${base58(uid)})`;
    } catch {
      return String(uid);
    }
  }
  return String(uid);
}

/**
 * True if the node matches the search query (label, topic, hostname, GPIB board, UID, also in base58, or the UUID of a
 * Kraken node, host, sensor or device).
 */
export function matchesQuery(node, query) {
  const needle = query.trim().toLowerCase();
  if (!needle) {
    return true;
  }
  const fields = [
    node.label,
    node.data.topic,
    node.data.hostname,
    node.data.board,
    node.status?.hostname,
    node.status?.address,
  ];
  if (node.data.uid !== undefined) {
    fields.push(formatUid(node.data.uid, node.data.subkind));
  }
  // The node id of a host is the UUID of its Kraken node, not its own
  const uuids = [node.ref?.id, node.data.device_uuid, node.kind === "kraken" ? node.data.node_id : null];
  return (
    fields.some((field) => typeof field === "string" && field.toLowerCase().includes(needle)) ||
    matchesUuid(uuids, needle)
  );
}

/**
 * Keep only the branches with a hit of the search `query` (see matchesQuery): the matching nodes, everything above them
 * (the path up to the Kraken node) and everything below them (e.g. the channels of a matching sensor). Every branch
 * without a hit is dropped, with the edges touching it. Returns {nodes, edges, matched}: `matched` is the set of the
 * ids of the matching nodes, null for an empty query (then the graph is returned as it is).
 */
export function searchGraph({ nodes, edges }, query) {
  if (!query.trim()) {
    return { nodes, edges, matched: null };
  }
  const matched = new Set(nodes.filter((node) => matchesQuery(node, query)).map((node) => node.id));
  const parents = new Map();
  const children = new Map();
  for (const edge of edges) {
    parents.set(edge.target, [...(parents.get(edge.target) ?? []), edge.source]);
    children.set(edge.source, [...(children.get(edge.source) ?? []), edge.target]);
  }
  // All nodes reachable from the hits upwards, then downwards
  const reach = (next) => {
    const seen = new Set(matched);
    const pending = [...matched];
    while (pending.length) {
      for (const id of (next.get(pending.pop()) ?? []).filter((id) => !seen.has(id))) {
        seen.add(id);
        pending.push(id);
      }
    }
    return seen;
  };
  const kept = new Set([...reach(parents), ...reach(children)]);
  return {
    nodes: nodes.filter((node) => kept.has(node.id)),
    edges: edges.filter((edge) => kept.has(edge.source) && kept.has(edge.target)),
    matched,
  };
}

/**
 * The MQTT topics of a node: its own (channel) or those of all channels below it, in natural order like the graph
 * (numbers by their value, "pid2" before "pid10").
 */
export function topicsOf(nodeId, { nodes, edges }) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const seen = new Set([nodeId]);
  const queue = [nodeId];
  const topics = [];
  while (queue.length) {
    const node = byId.get(queue.shift());
    if (node.kind === "channel") {
      topics.push(node.data.topic);
    }
    for (const edge of edges) {
      if (edge.source === node.id && !seen.has(edge.target)) {
        seen.add(edge.target);
        queue.push(edge.target);
      }
    }
  }
  return topics.sort(naturalCompare);
}

/**
 * The lineage of a node: the node, all its ancestors (every path up to the Kraken nodes) and all its descendants, and
 * the edges between them. Returns {nodes, edges}: sets of node ids and of the edges (the objects of `edges`).
 */
export function lineage(nodeId, edges) {
  const nodes = new Set([nodeId]);
  const kept = new Set();
  const follow = (from, to) => {
    const pending = [nodeId];
    while (pending.length) {
      const id = pending.pop();
      for (const edge of edges.filter((edge) => edge[from] === id)) {
        kept.add(edge);
        if (!nodes.has(edge[to])) {
          nodes.add(edge[to]);
          pending.push(edge[to]);
        }
      }
    }
  };
  follow("target", "source");
  follow("source", "target");
  return { nodes, edges: kept };
}

/** The nodes directly connected to a node: {parents, children}, in API order. */
export function neighbours(nodeId, { nodes, edges }) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const order = (a, b) => a.order - b.order;
  return {
    parents: edges
      .filter((edge) => edge.target === nodeId)
      .map((edge) => byId.get(edge.source))
      .sort(order),
    children: edges
      .filter((edge) => edge.source === nodeId)
      .map((edge) => byId.get(edge.target))
      .sort(order),
  };
}

/** Index the response of GET /api/live/channels/ by topic. */
export function liveMap(channels) {
  return new Map((channels ?? []).map((channel) => [channel.topic, channel]));
}

/** The number of channel nodes currently receiving data. */
export function receivingCount(nodes, live) {
  return nodes.filter((node) => node.kind === "channel" && live.has(node.data.topic)).length;
}
