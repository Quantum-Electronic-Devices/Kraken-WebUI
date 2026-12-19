/**
 * How Kraken nodes (sensor daemon instances) are shown. Node ids are UUIDs, which mean nothing to humans.
 *
 * Each running node publishes its label, hostname and IP address (`nodes/<node_id>/info`) and whether it is online
 * (`nodes/<node_id>/online`). The web interface collects them (GET /api/live/devices/, `nodes`), and the pages pass
 * them to `setKnownNodes()`. A known node is shown by its label, with the hostname, the address and its state as the
 * tooltip. A node that never published its info is shown by the first 8 hex digits of its id. This is the only place
 * that turns a node id into text.
 */

import { getJSON } from "../lib/api.js";

export const ZERO_UUID = "00000000-0000-0000-0000-000000000000";
export const UNASSIGNED_WARNING = "Unassigned: every running Kraken node will serve this host";

/** node id (lower case) -> {node_id, online, label, hostname, address, version, started} */
const known = new Map();

const key = (nodeId) => String(nodeId).toLowerCase();

/** Replace the known nodes by the `nodes` of GET /api/live/devices/. */
export function setKnownNodes(nodes) {
  known.clear();
  for (const node of nodes ?? []) {
    if (node && node.node_id) {
      known.set(key(node.node_id), node);
    }
  }
}

/** Load the known nodes from `url` (GET /api/live/devices/). Without a url or on errors, the node ids are shown. */
export async function loadKnownNodes(url, { fetchFn = globalThis.fetch } = {}) {
  if (!url) {
    return;
  }
  try {
    setKnownNodes((await getJSON(url, { fetchFn })).nodes);
  } catch {
    // The ids are shown instead of the labels.
  }
}

/** The status a node published, or null if it is not known. */
export function knownNode(nodeId) {
  return known.get(key(nodeId)) ?? null;
}

/** The ids of all nodes that published their status. */
export function knownNodeIds() {
  return [...known.values()].map((node) => node.node_id);
}

/** "Online", "Offline" or "State unknown" */
export function onlineText(node) {
  if (node?.online === true) {
    return "Online";
  }
  return node?.online === false ? "Offline" : "State unknown";
}

/** "lab1-pi (192.168.1.23)", "lab1-pi", "192.168.1.23" or null */
export function hostText(node) {
  const parts = [node?.hostname, node?.address].filter((part) => part);
  if (parts.length === 2) {
    return `${parts[0]} (${parts[1]})`;
  }
  return parts[0] ?? null;
}

/** Whether a host's node id means "served by every node" (missing, null or the zero UUID). */
export function isUnassigned(nodeId) {
  return nodeId === null || nodeId === undefined || nodeId === "" || nodeId === ZERO_UUID;
}

/**
 * The text and tooltip of an assigned node: its label, or the short id if the label is unknown. The tooltip names the
 * host, the address, the state and the id. `online` is true, false or null (unknown). `named` is true if the text is
 * the label, false if it is the short id.
 */
export function nodeDisplay(nodeId) {
  const id = String(nodeId);
  const node = knownNode(id);
  const short = id.replace(/-/g, "").slice(0, 8);
  if (node === null) {
    return { text: short, title: id, online: null, named: false };
  }
  const lines = [node.label, hostText(node), onlineText(node), id];
  return {
    text: node.label || short,
    title: lines.filter((line) => line).join("\n"),
    online: node.online ?? null,
    named: Boolean(node.label),
  };
}

/** The ids of the (non-virtual) Kraken nodes of a topology graph (`GET /api/topology/graph/`). */
export function krakenNodeIds(graph) {
  return graph.nodes
    .filter((node) => node.kind === "kraken" && node.data && node.data.node_id && !node.data.virtual)
    .map((node) => node.data.node_id);
}
