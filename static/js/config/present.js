/**
 * The small presentation map of the configuration pages: nicer titles and cells for a few well-known fields.
 *
 * Everything here is optional polish. A field that is not mentioned is rendered generically from its descriptor, so a
 * new field in the daemon's schema shows up without changes to this file.
 */

import { h } from "../lib/dom.js";
import { base58, capitalize } from "../lib/format.js";
import { humanize } from "./descriptors.js";

/** Field titles that read better than the ones derived from the field names. */
const FIELD_TITLES = {
  uid: "UID",
  id: "UUID",
  node_id: "Kraken node",
  board: "GPIB board",
  pad: "GPIB PAD",
  sad: "GPIB SAD",
  trigger_only_on_change: "Publish value only on change",
  kwargs: "kwargs",
  args: "args",
};

/**
 * Tooltips of fields, shown when the mouse is over the field (over the legend of a group). "{name}" is replaced by the
 * current value of the top level field `name`, see fillTooltip().
 */
export const FIELD_TOOLTIPS = {
  trigger_only_on_change: "Uncheck, if you want evenly spaced data",
  on_connect: "Run once when the device is initialized",
  on_read: "Run every {interval} seconds. The return value is published.",
  on_after_read: "Run after every read attempt",
  on_disconnect: "Run once before disconnecting the device",
};

/**
 * Tooltips of the fields of a function call (FunctionCall of configdb/schema.py: on_connect, on_read, on_after_read
 * and on_disconnect). The daemon calls getattr(sensor, function)(*args, **kwargs).
 */
export const FUNCTION_CALL_TOOLTIPS = {
  function:
    "The name of the method that is called on the sensor.\n\n" +
    "Example:\n" +
    "query_number(*args, **kwargs) -> query_number\n" +
    "set_moving_average_configuration(*args, **kwargs) -> set_moving_average_configuration",
  args: 'The positional arguments of the call, as a JSON list.\n\nquery_number("READ?") -> ["READ?"]',
  kwargs:
    "The keyword arguments of the call, as a JSON object.\n\n" +
    'query_number(scpi_terminator="\\r\\n") -> {"scpi_terminator": "\\r\\n"}',
};

/** Whether a fieldset descriptor is a function call: it has the fields function, args and kwargs. */
function isFunctionCall(parent) {
  const names = new Set(parent.fields.map((field) => field.name));
  return ["function", "args", "kwargs"].every((name) => names.has(name));
}

/**
 * The tooltip of a field, or undefined. `parent` is the fieldset descriptor the field belongs to (if any): the fields
 * of a function call have their own tooltips, a field named "function" elsewhere does not get them.
 */
export function fieldTooltip(desc, parent) {
  if (parent && isFunctionCall(parent) && Object.hasOwn(FUNCTION_CALL_TOOLTIPS, desc.name)) {
    return FUNCTION_CALL_TOOLTIPS[desc.name];
  }
  return Object.hasOwn(FIELD_TOOLTIPS, desc.name) ? FIELD_TOOLTIPS[desc.name] : undefined;
}

/**
 * Replace "{name}" in a tooltip by `valueOf(name)`, or by the name itself while the field is empty or missing:
 * "Run every {interval} seconds" -> "Run every 0.5 seconds".
 */
export function fillTooltip(text, valueOf) {
  return text.replace(/\{(\w+)\}/g, (match, name) => valueOf(name)?.trim() || name);
}

const SECONDS = { name: "seconds", symbol: "s" };

/**
 * The units of number fields by field name, in every collection: shown in the input box by name and symbol. The daemon
 * takes all intervals and timeouts in seconds.
 */
const FIELD_UNITS = {
  enumeration_interval: SECONDS,
  interval: SECONDS,
  reconnect_interval: SECONDS,
  timeout: SECONDS,
};

/** The unit {name, symbol} of a field, e.g. {name: "seconds", symbol: "s"}, or null. */
export function fieldUnit(desc) {
  return Object.hasOwn(FIELD_UNITS, desc.name) ? FIELD_UNITS[desc.name] : null;
}

/** The examples shown in the empty inputs of a channel, by field name. */
export const FIELD_EXAMPLES = { topic: "sensors/room1/temperature", unit: "K" };

/** Top level fields shown first in the "General" fieldset of the editor. */
export const FIRST_FIELDS = ["label"];

/** Fields that span the whole row at the top level and two cells inside list items and map entries. */
export const WIDE_FIELDS = new Set(["description", "topic", "kwargs"]);

/** Text fields that get a multi-line input at the top level. */
export const MULTILINE_FIELDS = new Set(["description"]);

/** Text fields that hold machine-readable values and use the monospace font. */
export const MONO_FIELDS = new Set(["topic", "function", "driver", "hostname"]);

/** Item nouns of lists that read better than the name of the model of their items, by field name. */
const LIST_ITEMS = { channels: "channel" };

/** The column order of the list: lower first, default 0 (then the order of the schema). */
export const COLUMN_PRIORITY = { driver: -1, channels: 1 };

/** "Trigger Only On Change" → "Trigger only on change", or the title from FIELD_TITLES. */
export function fieldTitle(desc) {
  if (desc.name && FIELD_TITLES[desc.name]) {
    return FIELD_TITLES[desc.name];
  }
  return capitalize(humanize(desc.title || desc.name || ""));
}

/** The legend, sub-title, key label and item noun of a keyed map. */
export function mapLabels(desc) {
  const item = humanize(desc.values.title || "entry");
  return { legend: fieldTitle(desc), sub: `${desc.name} · map of key → ${item}`, key: "key", item };
}

/**
 * The sub-title of a fieldset: its description, else for a nested model the field name and the model, like the lists:
 * "on_read · function call".
 */
export function fieldsetSub(desc) {
  if (desc.description) {
    return desc.description;
  }
  return desc.model ? `${desc.name} · ${humanize(desc.model)}` : null;
}

/**
 * The legend, sub-title and item noun of a list. The items of a list with a `key` are told apart by that field, e.g.
 * the channels by their sid: the labels name it.
 */
export function listLabels(desc) {
  const item = LIST_ITEMS[desc.name] ?? humanize(desc.items.title || "item");
  const legend = fieldTitle(desc);
  return desc.key
    ? { legend, sub: `${desc.name} · list of ${item}s, by ${desc.key}`, key: desc.key, item }
    : { legend, sub: `${desc.name} · list of ${item}s, in order`, item };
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
