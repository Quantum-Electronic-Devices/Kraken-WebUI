/**
 * The columns of the document list, chosen from the descriptor tree.
 *
 * Generic rule: the top level scalar fields (text, numbers, uuid, reference, select, checkbox, date-time) in schema
 * order, then "Enabled" and "Modified". Nested objects, keyed maps and JSON are skipped, as are the label and
 * description (shown in the title column) and the server managed fields. Of the lists, only those of `COUNTS` are
 * shown, as the number of their items. `CELLS` and `MERGED` are the small presentation map for nicer cells of
 * well-known fields.
 */

import { h, stateBadge, warningIcon } from "../lib/dom.js";
import { formatDateTime, sensorHostAddress } from "../lib/format.js";
import { SCALAR_WIDGETS, editableFields } from "./descriptors.js";
import { UNASSIGNED_WARNING, isUnassigned, knownNode, nodeDisplay } from "./nodes.js";
import { COLUMN_PRIORITY, MONO_FIELDS, fieldTitle, isTinkerforgeUid, uidBase58 } from "./present.js";

const TITLE_FIELDS = new Set(["label", "description", "enabled"]);
const MONO_WIDGETS = new Set(["uuid", "int-or-string", "integer", "number"]);
const DASH = "–";

function empty(value) {
  return value === null || value === undefined || value === "";
}

/**
 * The Kraken node of a host: an amber warning and "Any node" if unassigned, otherwise the label of the node (the short
 * node id if the node never published its label). The hostname, the address and the state are the tooltip.
 */
export function nodeCell(nodeId) {
  if (isUnassigned(nodeId)) {
    return h("span", { class: "config-node" }, warningIcon(UNASSIGNED_WARNING), "Any node");
  }
  const display = nodeDisplay(nodeId);
  const named = knownNode(nodeId)?.label;
  return h(
    "span",
    {
      class: [!named && "mono", "config-node-id", display.online === false && "config-node-id--offline"],
      title: display.title,
    },
    display.text,
  );
}

/**
 * "192.168.1.40:1234 · pad 22", an IPv6 address in brackets, or "board gpib0 · pad 5". A `sad` of 0 is disabled and
 * left out.
 */
export function addressText(doc) {
  const parts = [
    sensorHostAddress(doc),
    empty(doc.pad) ? "" : `pad ${doc.pad}`,
    empty(doc.sad) || doc.sad === 0 ? "" : `sad ${doc.sad}`,
  ];
  return parts.filter((part) => part).join(" · ") || DASH;
}

/** A short form of an id that is not known (e.g. a reference to a deleted document). */
function shortId(id) {
  return h("span", { class: "mono", title: String(id) }, String(id).slice(0, 8));
}

/** Cells of well-known fields: (doc, value, context) -> node or text. */
const CELLS = {
  driver: (doc, value) =>
    empty(value) ? DASH : h("span", { class: ["tag", doc.enabled === false && "tag--disabled"] }, value),
};

/**
 * Fields shown together in one column, {title, fields, requires, className, cell}, if the collection has the fields
 * `requires`. The column appears where the first field would be.
 */
const MERGED = [
  {
    title: "Address",
    fields: ["hostname", "port", "board", "pad", "sad"],
    requires: ["hostname", "port"],
    className: "mono",
    cell: (doc) => addressText(doc),
  },
];

/** Lists shown as the number of their items. */
const COUNTS = { channels: "Channels" };

function genericCell(field, collection) {
  if (field.hint === "kraken-node-id") {
    return (doc, value) => nodeCell(value);
  }
  if (isTinkerforgeUid(collection.slug, field)) {
    return (doc, value) => (uidBase58(value) === null ? String(value ?? DASH) : `${value} (${uidBase58(value)})`);
  }
  if (CELLS[field.name]) {
    return CELLS[field.name];
  }
  if (field.widget === "checkbox") {
    return (doc, value) => (empty(value) ? DASH : stateBadge(value));
  }
  if (field.widget === "datetime") {
    return (doc, value) => formatDateTime(value);
  }
  if (field.widget === "reference") {
    return (doc, value, ctx) => {
      if (empty(value)) {
        return DASH;
      }
      const target = (ctx.references[field.reference] ?? []).find((item) => item.id === value);
      return target ? target.label || shortId(value) : shortId(value);
    };
  }
  return (doc, value) => (empty(value) ? DASH : typeof value === "object" ? JSON.stringify(value) : String(value));
}

/**
 * The columns of a collection: [{key, title, className, cell(doc, ctx), sortValue(doc)}]. `ctx` holds
 * {references: {slug: [docs]}}. The table is sorted by the text of the cells, or by `sortValue` if a column has one.
 */
export function listColumns(collection) {
  const fields = editableFields(collection.form);
  const names = new Set(fields.map((field) => field.name));
  const merged = MERGED.filter((item) => item.requires.every((name) => names.has(name)));
  const consumed = new Set(merged.flatMap((item) => item.fields));
  const columns = [];
  fields.forEach((field, index) => {
    const group = merged.find((item) => item.fields[0] === field.name);
    if (group) {
      columns.push({
        key: group.title.toLowerCase(),
        title: group.title,
        className: group.className,
        order: index,
        cell: (doc) => group.cell(doc),
      });
    } else if (COUNTS[field.name] && field.widget === "list") {
      columns.push({
        key: field.name,
        title: COUNTS[field.name],
        order: index,
        cell: (doc) => String(Array.isArray(doc[field.name]) ? doc[field.name].length : 0),
      });
    } else if (SCALAR_WIDGETS.has(field.widget) && !TITLE_FIELDS.has(field.name) && !consumed.has(field.name)) {
      const cell = genericCell(field, collection);
      const mono = MONO_FIELDS.has(field.name) || MONO_WIDGETS.has(field.widget);
      columns.push({
        key: field.name,
        title: fieldTitle(field),
        className: mono && !CELLS[field.name] && field.hint !== "kraken-node-id" ? "mono" : null,
        order: index,
        cell: (doc, ctx) => cell(doc, doc[field.name], ctx),
      });
    }
  });
  columns.sort((a, b) => (COLUMN_PRIORITY[a.key] ?? 0) - (COLUMN_PRIORITY[b.key] ?? 0) || a.order - b.order);
  if (names.has("enabled")) {
    columns.push({ key: "enabled", title: "Enabled", cell: (doc) => stateBadge(doc.enabled !== false) });
  }
  if (collection.form.fields.some((field) => field.name === "date_modified")) {
    columns.push({
      key: "date_modified",
      title: "Modified",
      className: "config-date",
      sortValue: (doc) => doc.date_modified,
      cell: (doc) =>
        h("span", { title: formatDateTime(doc.date_modified) }, formatDateTime(doc.date_modified).slice(0, 10)),
    });
  }
  return columns;
}
