/**
 * The names of the channels of Tinkerforge devices and LabNodes. Each entry of the `channels` list of their sensor
 * configs has the secondary id (sid) of its channel. The names come from the device libraries of the daemon
 * (`device_types` of the
 * collection in GET schema/, see configdb/device_types.py) and depend on the type of the device, which only the device
 * itself tells: it is published while the device is online (`device_type` of the live devices, see
 * realtime/presence.py). Without it, the sids are shown as they are.
 *
 * The device type lists the functions of the device as well: the daemon calls the function calls of `on_connect` on
 * the device object of the library, `function` is the name of one of its methods. The libraries take the arguments by
 * name only: the calls are saved with `kwargs`, without `args`.
 */

/** The list of a sensor config whose items are told apart by their sid. */
export const CHANNEL_LIST = "channels";

/** The list of function calls of a sensor config that are called on the device, and the fields of a call. */
export const FUNCTION_LIST = "on_connect";
export const FUNCTION_FIELD = "function";
export const ARGS_FIELD = "args";

/** The text of a sid: "get_temperature (0)", "(5)" for a sid the device type does not list. */
export function channelLabel(sid, channels = []) {
  const name = channels.find((channel) => String(channel.sid) === String(sid))?.name;
  return name ? `${name} (${sid})` : `(${sid})`;
}

/**
 * The text of a function with its parameters, "set_status_led_config(config: LedConfig | int = …)", or null if
 * `functions` ([{name, signature}]) does not list it.
 */
export function functionText(name, functions = []) {
  const found = functions.find((item) => item.name === name);
  return found ? `${found.name}${found.signature}` : null;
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
 * The device type {name, channels: [{sid, name}], functions: [{name, signature}]} of the live device of a document
 * (see liveDevice()), or null if the device is not online, did not publish its type (older daemons, other devices) or
 * the libraries do not know it.
 * `types` is the `device_types` of the collection. 0 is a valid type.
 */
export function deviceTypeOf(collection, devices, value) {
  const types = collection.device_types;
  const type = types ? liveDevice(collection.slug, devices, value)?.device_type : null;
  return Number.isInteger(type) && Object.hasOwn(types, String(type)) ? types[String(type)] : null;
}
