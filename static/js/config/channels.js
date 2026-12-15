/**
 * The names of the channels of Tinkerforge devices and LabNodes. The `config` map of their sensor configs is keyed by
 * the secondary id (sid) of each channel. The names come from the device libraries of the daemon (`device_types` of the
 * collection in GET schema/, see configdb/device_types.py) and depend on the type of the device, which only the device
 * itself tells: it is published while the device is online (`device_type` of the live devices, see
 * realtime/presence.py). Without it, the sids are shown as they are.
 */

/** The keyed map of a sensor config that is keyed by sid. */
export const CHANNEL_MAP = "config";

/** The text of a sid: "TEMPERATURE · get_temperature (0)", "(5)" for a sid the device type does not list. */
export function channelLabel(sid, channels = []) {
  const name = channels.find((channel) => String(channel.sid) === String(sid))?.name;
  return name ? `${name} (${sid})` : `(${sid})`;
}

/**
 * The live device of a document: a Tinkerforge device by its UID (`value.uid`, the UID in the form), a LabNode by its
 * device uuid, which is the id of its config (`value.id`). Null if it is not online.
 */
export function liveDevice(slug, devices, value) {
  if (slug === "labnode-sensors") {
    const id = String(value?.id ?? "").toLowerCase();
    return devices.find((device) => String(device.device_uuid).toLowerCase() === id) ?? null;
  }
  const uid = value?.uid;
  return Number.isInteger(uid) ? (devices.find((device) => device.uid === uid) ?? null) : null;
}

/**
 * The device type {name, channels: [{sid, name}]} of the live device of a document (see liveDevice()), or null if the
 * device is not online, did not publish its type (older daemons, other devices) or the libraries do not know it.
 * `types` is the `device_types` of the collection. 0 is a valid type.
 */
export function deviceTypeOf(collection, devices, value) {
  const types = collection.device_types;
  const type = types ? liveDevice(collection.slug, devices, value)?.device_type : null;
  return Number.isInteger(type) && Object.hasOwn(types, String(type)) ? types[String(type)] : null;
}
