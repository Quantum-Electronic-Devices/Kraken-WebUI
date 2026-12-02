/**
 * How Kraken nodes (sensor daemon instances) are shown. Node ids are UUIDs, which mean nothing to humans.
 *
 * For now a node is shown by the first 8 hex digits of its id, with the full id as the tooltip. This is the only place
 * that turns a node id into text, so a later name lookup (e.g. from the daemon's MQTT status) only has to change
 * `nodeDisplay()`.
 */

export const ZERO_UUID = "00000000-0000-0000-0000-000000000000";
export const UNASSIGNED_WARNING = "Unassigned: every running Kraken node will serve this host";

/** Whether a host's node id means "served by every node" (missing, null or the zero UUID). */
export function isUnassigned(nodeId) {
  return nodeId === null || nodeId === undefined || nodeId === "" || nodeId === ZERO_UUID;
}

/** The text and tooltip of an assigned node. */
export function nodeDisplay(nodeId) {
  const id = String(nodeId);
  return { text: id.replace(/-/g, "").slice(0, 8), title: id };
}

/** The ids of the (non-virtual) Kraken nodes of a topology graph (`GET /api/topology/graph/`). */
export function krakenNodeIds(graph) {
  return graph.nodes
    .filter((node) => node.kind === "kraken" && node.data && node.data.node_id && !node.data.virtual)
    .map((node) => node.data.node_id);
}
