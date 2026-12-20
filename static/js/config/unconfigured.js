/**
 * Devices without a sensor config: Tinkerforge devices and LabNodes, that a host found, but that have no config yet
 * (see realtime/presence.py, `"configured": false`). They send no data until a config is created for them.
 */

import { h, icon } from "../lib/dom.js";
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

/**
 * The note above the table of a sensor collection that lists the devices without a config, with a link to create one
 * for each, if the user may (`canEdit`). The list is collapsed unless `open`; `onToggle(open)` is called when the user
 * opens or closes it, so that a repaint keeps the state. Null if there are none.
 */
export function unconfiguredNote(found, subkind, { configUrl, canEdit, open = false, onToggle = () => {} }) {
  if (!found.length) {
    return null;
  }
  const count = found.length;
  const details = h(
    "details",
    { class: "config-unconfigured__body", open },
    h(
      "summary",
      {},
      h(
        "span",
        {},
        `${plural(count, KIND_NAMES[subkind])} ${count === 1 ? "was" : "were"} found without a config. ` +
          `${count === 1 ? "It sends" : "They send"} no data until a config is created.`,
      ),
      icon("chevron-down"), // on the right, turned up while the list is open
    ),
    h(
      "ul",
      { class: "config-unconfigured__list" },
      found.map(({ device, host }) =>
        h(
          "li",
          {},
          h("span", {}, device.driver || "Unknown device"),
          h("span", { class: "mono" }, `UID ${formatUid(device.uid, subkind)}`),
          h("span", { class: "config-unconfigured__host" }, host.label || host.host_uuid),
          canEdit
            ? h("a", { href: newConfigUrl(configUrl, subkind, device.uid, device.device_uuid) }, "Create config")
            : null,
        ),
      ),
    ),
  );
  details.addEventListener("toggle", () => onToggle(details.open));
  return h("div", { class: "alert alert--info config-unconfigured", role: "status" }, icon("runtime"), details);
}
