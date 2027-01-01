/**
 * Devices without a sensor config: Tinkerforge devices and LabNodes, that a host found, but that have no config yet
 * (see realtime/presence.py, `"configured": false`). They send no data until a config is created for them.
 */

import { alertBox, h, icon } from "../lib/dom.js";
import { plural } from "../lib/format.js";
import { naturalCompare } from "../lib/sort.js";
import { formatUid } from "../topology/model.js";

/** The sensor kinds whose devices are found by the hosts, by the slug of their collection. */
export const DISCOVERED_KINDS = { "tinkerforge-sensors": "tinkerforge", "labnode-sensors": "labnode" };

const KIND_NAMES = { tinkerforge: "Tinkerforge device", labnode: "LabNode" };

/**
 * The kind of devices a host finds, by the driver of the host. The daemon names its Tinkerforge driver "tinkerforge2",
 * the plain name is accepted as well (see topology/graph.py).
 */
const HOST_KINDS = { tinkerforge: "tinkerforge", tinkerforge2: "tinkerforge", labnode: "labnode" };

/**
 * The link to a new sensor config of a device without one. A config gets the UID (the serial number of a LabNode), a
 * LabNode config also the device UUID as its id, because a LabNode is matched by the id of its config.
 */
export function newConfigUrl(configUrl, subkind, uid, deviceUuid) {
  const query = new URLSearchParams(uid === null || uid === undefined ? {} : { uid: String(uid) });
  if (subkind === "labnode") {
    query.set("id", deviceUuid);
  }
  return `${configUrl}${subkind}-sensors/new/?${query}`;
}

/**
 * The devices of the kind `subkind` without a config in the device list of the API ({devices, hosts}), each as
 * {device, host} with the host that found it, sorted by host label and UID.
 */
export function unconfiguredDevices({ devices = [], hosts = [] }, subkind) {
  const byUuid = new Map(hosts.map((host) => [String(host.host_uuid).toLowerCase(), host]));
  const label = ({ host }) => String(host.label ?? "");
  const uid = ({ device }) => device.uid ?? -1;
  return devices
    .filter((device) => device.configured === false)
    .map((device) => ({ device, host: byUuid.get(String(device.host_uuid).toLowerCase()) }))
    .filter(({ host }) => host !== undefined && HOST_KINDS[host.driver] === subkind)
    .sort((a, b) => naturalCompare(label(a), label(b)) || uid(a) - uid(b));
}

/** The entries {device, host} by device name: [name, entries], sorted by name; the entries keep their order. */
function groupByDevice(found) {
  const groups = new Map();
  for (const entry of found) {
    const name = entry.device.driver || "Unknown device";
    groups.set(name, [...(groups.get(name) ?? []), entry]);
  }
  return [...groups].sort(([a], [b]) => naturalCompare(a, b));
}

/** A collapsible part of the note; `onToggle(open)` is called when the user opens or closes it. */
function collapsible(className, open, onToggle, summary, content) {
  const details = h("details", { class: className, open }, h("summary", {}, summary), content);
  details.addEventListener("toggle", () => onToggle(details.open));
  return details;
}

/** What the user opened in the note: the whole list (`open`) and the names of the devices (`groups`). */
export const closedNote = () => ({ open: false, groups: new Set() });

/**
 * The note above the table of a sensor collection that lists the devices without a config, grouped by the name of the
 * device, with a link to create a config for each, if the user may (`canEdit`). The list and its groups are collapsed
 * unless they are open in `state` (see closedNote()), which follows the user, so that a repaint keeps them. Null if
 * there are none.
 */
export function unconfiguredNote(found, subkind, { configUrl, canEdit, state = closedNote() }) {
  if (!found.length) {
    return null;
  }
  const count = found.length;
  const row = ({ device, host }) =>
    h(
      "li",
      {},
      h("span", { class: "mono" }, `UID ${formatUid(device.uid, subkind)}`),
      h("span", { class: "config-unconfigured__host" }, host.label || host.host_uuid),
      canEdit
        ? h("a", { href: newConfigUrl(configUrl, subkind, device.uid, device.device_uuid) }, "Create config")
        : null,
    );
  const group = ([name, entries]) =>
    collapsible(
      "config-unconfigured__group",
      state.groups.has(name),
      (open) => (open ? state.groups.add(name) : state.groups.delete(name)),
      [icon("chevron-down"), h("span", {}, name), h("span", { class: "count" }, String(entries.length))],
      h("ul", { class: "config-unconfigured__list" }, entries.map(row)),
    );
  const details = collapsible(
    "config-unconfigured__body",
    state.open,
    (open) => {
      state.open = open;
    },
    [
      h(
        "span",
        {},
        `${plural(count, KIND_NAMES[subkind])} ${count === 1 ? "was" : "were"} found without a config. ` +
          `${count === 1 ? "It sends" : "They send"} no data until a config is created.`,
      ),
      icon("chevron-down"), // on the right, turned up while the list is open
    ],
    groupByDevice(found).map(group),
  );
  return alertBox("info", "runtime", details, { role: "status", class: "config-unconfigured" });
}
