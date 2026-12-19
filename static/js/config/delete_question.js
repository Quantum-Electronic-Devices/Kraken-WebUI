/**
 * What the dialog before deleting a document asks (lib/confirm_dialog.js). Deleting a host does not delete its
 * sensors, so for a host the dialog names the sensors that stop and offers to delete them as well: the generic sensors
 * that use the host keep a reference to a host that is gone, and the Tinkerforge or LabNode sensors are no longer
 * found if no other host of their driver is left. Both come from the topology graph (topology/graph.py).
 */
import { plural } from "../lib/format.js";

const NONE = Object.freeze({ generic: [], discovered: [] });

/**
 * The sensors that stop if the host `hostId` is deleted, from the topology `graph`: {generic, discovered}, each a list of
 * {label, ref} sorted like the graph, `ref` being {collection, id} of the sensor's document. Both are empty if the host
 * is not in the graph.
 */
export function hostDeleteEffects(graph, hostId) {
  const id = String(hostId).toLowerCase();
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const host = graph.nodes.find(
    (node) => node.kind === "host" && node.ref?.collection === "hosts" && String(node.ref.id).toLowerCase() === id,
  );
  if (!host) {
    return NONE;
  }
  const targets = (source, kind) =>
    graph.edges.filter((edge) => edge.source === source && edge.kind === kind).map((edge) => nodes.get(edge.target));
  const sensor = (node) => ({ label: node.label, ref: node.ref });
  const generic = targets(host.id, "connects").filter((node) => node.kind === "sensor");
  // Any host of a driver may find the sensors of the driver: they are only lost with its last host
  const discovered = targets(host.id, "may_discover")
    .filter((group) => group.data?.hosts === 1)
    .flatMap((group) => targets(group.id, "contains"));
  return { generic: generic.map(sensor), discovered: discovered.map(sensor) };
}

/** The value of the checkbox of a sensor: "<collection>/<id>". */
export const sensorValue = (ref) => `${ref.collection}/${ref.id}`;

/**
 * The content of the dialog before deleting the document `title`: {title, text, groups}, with a group of checkboxes
 * for each kind of sensor that stops if it is a host.
 */
export function deleteDialog(title, effects = NONE) {
  const options = (sensors) => sensors.map((s) => ({ value: sensorValue(s.ref), label: s.label }));
  const groups = [];
  const { generic, discovered } = effects;
  if (generic.length) {
    const what =
      generic.length === 1 ? "uses this host and stops until it gets" : "use this host and stop until they get";
    groups.push({
      text: `${plural(generic.length, "generic sensor")} ${what} another one. Delete as well:`,
      options: options(generic),
    });
  }
  if (discovered.length) {
    const what =
      discovered.length === 1 ? "is only found by this host and stops" : "are only found by this host and stop";
    groups.push({
      text: `${plural(discovered.length, "sensor")} ${what} being read. Delete as well:`,
      options: options(discovered),
    });
  }
  return { title: `Delete "${title}"?`, text: "This cannot be undone.", groups };
}
