/**
 * Helpers for the form descriptors of the configuration database (see configdb/schema_ui.py for the format).
 *
 * Nothing in here knows about individual collections or fields: everything is derived from the descriptor tree.
 */

import { ApiError } from "../lib/api.js";

/** Widgets of a single value (rendered as one input). */
export const SCALAR_WIDGETS = new Set([
  "text",
  "integer",
  "number",
  "checkbox",
  "select",
  "uuid",
  "datetime",
  "int-or-string",
  "reference",
]);

/** Whether a descriptor is rendered as a group of fields (a fieldset, list or keyed map). */
export function isComposite(desc) {
  return desc.widget === "fieldset" || desc.widget === "list" || desc.widget === "keyed-map";
}

/**
 * Find the collection with the given slug in the response of `GET schema/`. An unknown one is an error that a page does
 * not load again for (lib/retry.js).
 */
export function findCollection(schema, slug) {
  const collection = schema.collections.find((item) => item.slug === slug);
  if (!collection) {
    throw new ApiError(`Unknown collection ${slug}`, 404);
  }
  return collection;
}

/** The top level fields of a document that the user may edit. */
export function editableFields(form) {
  return form.fields.filter((field) => !field.read_only);
}

/** The server managed fields (id, timestamps, the type of a sensor). */
export function readOnlyFields(form) {
  return form.fields.filter((field) => field.read_only);
}

/**
 * Turn a model or field title into words: "TinkerforgeChannelModel" -> "tinkerforge channel",
 * "FunctionCall" -> "function call", "On Connect" -> "on connect".
 */
export function humanize(title) {
  return String(title)
    .replace(/Model$/, "")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/_/g, " ")
    .trim()
    .toLowerCase();
}

/** The initial value of a field in a new document: its default, or an empty value of the matching type. */
export function initialValue(desc) {
  if (desc.has_default) {
    return structuredClone(desc.default);
  }
  if (desc.nullable) {
    return null;
  }
  switch (desc.widget) {
    case "fieldset":
      return Object.fromEntries(
        desc.fields.filter((field) => !field.read_only).map((field) => [field.name, initialValue(field)]),
      );
    case "list":
      return [];
    case "keyed-map":
      return {};
    case "checkbox":
      return false;
    case "json":
      return desc.type === "array" ? [] : desc.type === "object" ? {} : null;
    case "select":
      return desc.choices[0];
    default:
      return "";
  }
}

/** The slugs of all collections referenced anywhere in a descriptor tree. */
export function referencedSlugs(desc, out = new Set()) {
  if (desc.widget === "reference") {
    out.add(desc.reference);
  }
  for (const child of [...(desc.fields ?? []), desc.items, desc.values]) {
    if (child) {
      referencedSlugs(child, out);
    }
  }
  return out;
}

/** Whether a descriptor tree contains a field with the given hint. */
export function hasHint(desc, hint) {
  if (desc.hint === hint) {
    return true;
  }
  return [...(desc.fields ?? []), desc.items, desc.values].some((child) => child && hasHint(child, hint));
}
