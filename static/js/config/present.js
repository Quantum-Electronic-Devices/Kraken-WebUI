/**
 * The small presentation map of the configuration pages: nicer titles and cells for a few well-known fields.
 *
 * Everything here is optional polish. A field that is not mentioned is rendered generically from its descriptor, so a
 * new field in the daemon's schema shows up without changes to this file.
 */

import { h } from "../lib/dom.js";
import { base58 } from "../lib/format.js";
import { humanize } from "./descriptors.js";

/** Field titles that read better than the ones derived from the field names. */
export const FIELD_TITLES = {
  uid: "UID",
  id: "UUID",
  node_id: "Kraken node",
  pad: "GPIB PAD",
  sad: "GPIB SAD",
  trigger_only_on_change: "Publish value only on change",
  kwargs: "kwargs",
  args: "args",
};

/** Tooltips of fields, shown when the mouse is over the field. */
export const FIELD_TOOLTIPS = {
  trigger_only_on_change: "Uncheck, if you want evenly spaced data",
};

/** A typical function call, shown in the tooltips of all its fields. The methods are those of the daemon's drivers. */
const FUNCTION_CALL_EXAMPLE =
  'Example: function "query_number", args ["READ?"] and kwargs {} result in the call query_number("READ?"): ' +
  "an SCPI device is sent the command READ? and the number it answers is the value of the sensor.";

/**
 * Tooltips of the fields of a function call (FunctionCall of configdb/schema.py: on_connect, on_read, on_after_read
 * and on_disconnect). The daemon calls getattr(sensor, function)(*args, **kwargs).
 */
export const FUNCTION_CALL_TOOLTIPS = {
  function:
    'The name of the method that is called on the sensor, e.g. "write" or "query_number" of an SCPI device, or ' +
    '"set_moving_average_configuration" of a Tinkerforge bricklet. It is called as function(*args, **kwargs).\n\n' +
    FUNCTION_CALL_EXAMPLE,
  args:
    'The positional arguments of the call, as a JSON list in the order of the method\'s parameters, e.g. ["READ?"] ' +
    "for the command of query_number or [5, 5] for set_moving_average_configuration. Leave it empty ([]) for none." +
    "\n\n" +
    FUNCTION_CALL_EXAMPLE,
  kwargs:
    'The keyword arguments of the call, as a JSON object of parameter name → value, e.g. {"scpi_terminator": "\\r\\n"} ' +
    'results in query_number("READ?", scpi_terminator="\\r\\n") for a device that ends its lines with CR LF. ' +
    "Leave it empty ({}) for none.\n\n" +
    FUNCTION_CALL_EXAMPLE,
};

/** Whether a fieldset descriptor is a function call: it has the fields function, args and kwargs. */
function isFunctionCall(parent) {
  const names = new Set(parent.fields.map((field) => field.name));
  return ["function", "args", "kwargs"].every((name) => names.has(name));
}

/**
 * The tooltip of a field, or undefined. `parent` is the fieldset descriptor the field belongs to (if any): the fields of
 * a function call have their own tooltips, a field named "function" elsewhere does not get them.
 */
export function fieldTooltip(desc, parent) {
  if (parent && isFunctionCall(parent) && Object.hasOwn(FUNCTION_CALL_TOOLTIPS, desc.name)) {
    return FUNCTION_CALL_TOOLTIPS[desc.name];
  }
  return Object.hasOwn(FIELD_TOOLTIPS, desc.name) ? FIELD_TOOLTIPS[desc.name] : undefined;
}

const SECONDS = { name: "seconds", symbol: "s" };

/**
 * The units of number fields by field name, in every collection: shown in the input box by name and symbol. The daemon
 * takes all intervals and timeouts in seconds.
 */
const FIELD_UNITS = {
  interval: SECONDS,
  reconnect_interval: SECONDS,
  timeout: SECONDS,
};

/** The unit {name, symbol} of a field, e.g. {name: "seconds", symbol: "s"}, or null. */
export function fieldUnit(desc) {
  return Object.hasOwn(FIELD_UNITS, desc.name) ? FIELD_UNITS[desc.name] : null;
}

/** Top level fields shown first in the "General" fieldset of the editor. */
export const FIRST_FIELDS = ["label"];

/** Text fields that span the whole row at the top level and two cells inside list items and map entries. */
export const WIDE_FIELDS = new Set(["description", "topic"]);

/** Text fields that get a multi-line input at the top level. */
export const MULTILINE_FIELDS = new Set(["description"]);

/** Text fields that hold machine-readable values and use the monospace font. */
export const MONO_FIELDS = new Set(["topic", "function", "driver", "hostname"]);

/** Labels of keyed maps, by field name. */
const MAP_LABELS = {
  config: { legend: "Channels", sub: "config · map of sid → channel", key: "sid", item: "channel" },
};

/** The column order of the list: lower first, default 0 (then the order of the schema). */
export const COLUMN_PRIORITY = { driver: -1 };

/** "Trigger Only On Change" -> "Trigger only on change", or the title from FIELD_TITLES. */
export function fieldTitle(desc) {
  if (desc.name && FIELD_TITLES[desc.name]) {
    return FIELD_TITLES[desc.name];
  }
  const words = humanize(desc.title || desc.name || "");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The legend, sub-title, key label and item noun of a keyed map. */
export function mapLabels(desc) {
  const item = humanize(desc.values.title || "entry");
  return (
    MAP_LABELS[desc.name] ?? { legend: fieldTitle(desc), sub: `${desc.name} · map of key → ${item}`, key: "key", item }
  );
}

/** The legend, sub-title and item noun of a list. */
export function listLabels(desc) {
  const item = humanize(desc.items.title || "item");
  return { legend: fieldTitle(desc), sub: `${desc.name} · list of ${item}s, in order`, item };
}

/** Whether the uid of a collection is a Tinkerforge UID (shown in base58 as well). */
export function isTinkerforgeUid(slug, desc) {
  return slug === "tinkerforge-sensors" && desc.name === "uid";
}

/** The base58 form of a Tinkerforge UID, or null if the value is not a non-negative integer. */
export function uidBase58(value) {
  return Number.isInteger(value) && value >= 0 ? base58(value) : null;
}

/** A live part of a field hint, e.g. "base58 Dm6" for Tinkerforge UIDs. Returns null for all other fields. */
export function liveHint(slug, desc) {
  if (!isTinkerforgeUid(slug, desc)) {
    return null;
  }
  return (text) => {
    const encoded = /^\d+$/.test(text.trim()) ? uidBase58(Number(text.trim())) : null;
    return encoded ? ["base58 ", h("span", { class: "mono config-uid" }, encoded)] : [];
  };
}
