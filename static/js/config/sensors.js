/**
 * The "Sensors" column of the hosts list, from the topology graph (GET /api/topology/graph/, see topology/graph.py).
 *
 * Generic sensors are linked to their host by a `connects` edge and counted. Tinkerforge and LabNode hosts discover
 * their sensors at runtime (a `may_discover` edge, or a discovery driver), so they show "by UID" instead of a number.
 */

import { h } from "../lib/dom.js";

/** Host drivers whose sensors are matched by UID at runtime (see DISCOVERY_HOST_DRIVERS in topology/graph.py). */
export const RUNTIME_HOST_DRIVERS = new Set(["tinkerforge", "tinkerforge2", "labnode"]);

/**
 * The sensors of each host document: Map of host document id -> {count, runtime}. A null graph gives null (unknown).
 */
export function hostSensors(graph) {
  if (!graph) {
    return null;
  }
  const hosts = new Map();
  for (const node of graph.nodes) {
    if (node.kind === "host" && node.ref) {
      hosts.set(node.id, { docId: node.ref.id, count: 0, runtime: RUNTIME_HOST_DRIVERS.has(node.data.driver) });
    }
  }
  for (const edge of graph.edges) {
    const host = hosts.get(edge.source);
    if (host && edge.kind === "connects") {
      host.count += 1;
    } else if (host && edge.kind === "may_discover") {
      host.runtime = true;
    }
  }
  return new Map([...hosts.values()].map(({ docId, count, runtime }) => [docId, { count, runtime }]));
}

/** The cell of a host: the number of its sensors, "by UID" (muted) for runtime matching, "–" if unknown. */
export function sensorsCell(doc, sensors) {
  const info = sensors?.get(String(doc.id));
  if (!info) {
    return "–";
  }
  if (info.runtime) {
    return h("span", { class: "muted", title: "Sensors are matched by UID at runtime" }, "by UID");
  }
  return String(info.count);
}

/** The "Sensors" column, placed before "Enabled" (or last). */
export function withSensorsColumn(columns) {
  const column = {
    key: "sensors",
    title: "Sensors",
    className: "config-sensors",
    cell: (doc, ctx) => sensorsCell(doc, ctx.sensors),
  };
  const index = columns.findIndex((item) => item.key === "enabled");
  const result = [...columns];
  result.splice(index === -1 ? result.length : index, 0, column);
  return result;
}
