/**
 * What the dialog before deleting a document asks (lib/confirm_dialog.js). Deleting a host does not delete its
 * sensors, so for a host the dialog names the sensors that stop and offers to delete them as well: the generic sensors
 * that use the host keep a reference to a host that is gone, and the Tinkerforge or LabNode sensors are no longer
 * found: those that only this host finds now (the live devices of GET /api/live/devices/), and all of a driver if no
 * other host of the driver is left. The sensors come from the topology graph (topology/graph.py).
 *
 * The sensor data database stores the data of a sensor by its uuid (the id of its document) and sid, not by its topic:
 * the data of a deleted sensor stays, but no longer has a config that names it. So for a sensor that has stored data,
 * or of which this is not known, the dialog says so and, while the sensor is enabled, offers to disable it instead.
 * For a host it says so while such a sensor is checked to be deleted as well.
 */
import { plural } from "../lib/format.js";
import { naturalCompare } from "../lib/sort.js";

const NONE = Object.freeze({ generic: [], discovered: [] });

/**
 * The sensors that stop if the host `hostId` is deleted, from the topology `graph` and the `devices` the hosts find now
 * ([{host_uuid, device_uuid}], the device uuid being the id of the sensor's document): {generic, discovered}, each a
 * list of {label, ref} sorted by label, `ref` being {collection, id} of the sensor's document. Both are empty if the
 * host is not in the graph.
 */
export function hostDeleteEffects(graph, hostId, devices = []) {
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
  // The hosts that find each sensor now. A device is only found by the host it is attached to, e.g. the bricklets of a
  // Tinkerforge stack, so a sensor that only this host finds stops. Any host of a driver may find the sensors of the
  // driver, so all of them stop with its last host, also those that are not found right now.
  const finders = new Map();
  for (const device of devices) {
    const key = String(device.device_uuid).toLowerCase();
    finders.set(key, [...(finders.get(key) ?? []), String(device.host_uuid).toLowerCase()]);
  }
  const onlyHere = (node) => {
    const hosts = finders.get(String(node.ref?.id).toLowerCase()) ?? [];
    return hosts.length > 0 && hosts.every((found) => found === id);
  };
  const discovered = targets(host.id, "may_discover").flatMap((group) =>
    targets(group.id, "contains").filter((node) => group.data?.hosts === 1 || onlyHere(node)),
  );
  // By name, numbers by their value: "Lab 2" before "Lab 10"
  const byLabel = (a, b) => naturalCompare(a.label, b.label);
  return { generic: generic.map(sensor).sort(byLabel), discovered: discovered.map(sensor).sort(byLabel) };
}

/** The value of the checkbox of a sensor: "<collection>/<id>". */
export const sensorValue = (ref) => `${ref.collection}/${ref.id}`;

/** What happens to the stored data of a deleted sensor, and how to keep the data with its config. */
const dataNote = (advice) =>
  `Deleting the sensor config will not delete the sensor data. To prevent orphaned data, ${advice}.`;

/**
 * The content of the dialog before deleting the document `title`: {title, text, groups}, with a group of checkboxes
 * for each kind of sensor that stops if it is a host. `stored` tells which sensors have stored data ({<uuid>: bool},
 * see GET /api/config/stored-data/); a sensor it does not name, and every sensor if it is null, may have some. While
 * such a sensor is checked, a `checkedNote` about the stored data is shown; the options of the others are `quiet`.
 * For a sensor (`sensor`: {id, enabled}) that may have data also a `note` about it and, if the sensor is enabled, the
 * label of the button that disables it instead (`alternative`).
 */
export function deleteDialog(title, effects = NONE, sensor = null, stored = null) {
  const mayHaveData = (id) => stored?.[String(id).toLowerCase()] !== false;
  const options = (sensors) =>
    sensors.map((s) => ({
      value: sensorValue(s.ref),
      label: s.label,
      ...(mayHaveData(s.ref.id) ? {} : { quiet: true }),
    }));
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
  const content = { title: `Delete "${title}"?`, text: "This cannot be undone.", groups };
  if ([...generic, ...discovered].some((s) => mayHaveData(s.ref.id))) {
    content.checkedNote = dataNote("keep the sensors");
  }
  if (!sensor || !mayHaveData(sensor.id)) {
    return content;
  }
  if (!sensor.enabled) {
    return { ...content, note: dataNote("keep the disabled sensor") };
  }
  return { ...content, note: dataNote("disable the sensor"), alternative: "Disable sensor" };
}
