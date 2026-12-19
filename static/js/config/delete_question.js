/**
 * The question before a document is deleted. Deleting a host does not delete its sensors, so for a host the question
 * names the sensors that stop: the generic sensors that use the host keep a reference to a host that is gone, and the
 * Tinkerforge or LabNode sensors are no longer found if no other host of their driver is left. Both come from the
 * topology graph (topology/graph.py).
 */
import { plural } from "../lib/format.js";

/** At most this many sensors are named, the rest are counted. */
export const MAX_NAMED = 5;

/**
 * The sensors that stop if the host `hostId` is deleted, from the topology `graph`: {generic, discovered}, each a list of
 * sensor labels sorted like the graph. Both are empty if the host is not in the graph.
 */
export function hostDeleteEffects(graph, hostId) {
  const id = String(hostId).toLowerCase();
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const host = graph.nodes.find(
    (node) => node.kind === "host" && node.ref?.collection === "hosts" && String(node.ref.id).toLowerCase() === id,
  );
  const targets = (source, kind) =>
    graph.edges.filter((edge) => edge.source === source && edge.kind === kind).map((edge) => nodes.get(edge.target));
  if (!host) {
    return { generic: [], discovered: [] };
  }
  const generic = targets(host.id, "connects").filter((node) => node.kind === "sensor");
  // Any host of a driver may find the sensors of the driver: they are only lost with its last host
  const discovered = targets(host.id, "may_discover")
    .filter((group) => group.data?.hosts === 1)
    .flatMap((group) => targets(group.id, "contains"));
  return { generic: generic.map((node) => node.label), discovered: discovered.map((node) => node.label) };
}

/** "DMM, Scope and 2 more": the first MAX_NAMED labels. */
export function namedList(labels) {
  const named = labels.slice(0, MAX_NAMED);
  const rest = labels.length - named.length;
  return rest ? `${named.join(", ")} and ${rest} more` : named.join(", ");
}

/** The question before deleting the document `title`, with the sensors that stop if it is a host. */
export function deleteQuestion(title, effects = { generic: [], discovered: [] }) {
  const lines = [`Delete "${title}"? This cannot be undone.`];
  const { generic, discovered } = effects;
  if (generic.length) {
    const what =
      generic.length === 1 ? "uses this host and stops until it gets" : "use this host and stop until they get";
    lines.push(`${plural(generic.length, "generic sensor")} ${what} another one: ${namedList(generic)}.`);
  }
  if (discovered.length) {
    const what =
      discovered.length === 1 ? "is only found by this host and stops" : "are only found by this host and stop";
    lines.push(`${plural(discovered.length, "sensor")} ${what} being read: ${namedList(discovered)}.`);
  }
  return lines.join("\n\n");
}
