/** Parts of the editor of a configuration document (pages/config_edit.js) that only show something. */

import { copyButton } from "../lib/clipboard.js";
import { alertBox, h } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";
import { readOnlyFields } from "./descriptors.js";
import { fieldTitle } from "./present.js";

/** An alert of the editor, hidden until its text is set with setAlert(). */
export const hiddenAlert = (kind, extra) =>
  alertBox(kind, "warning", null, { role: "alert", class: extra, hidden: true });

/** The side panel "Document": the read-only fields and the MongoDB collection. */
export function documentPanel(collection, doc) {
  const rows = readOnlyFields(collection.form).map((field) => {
    const value = doc ? doc[field.name] : null;
    const text = field.widget === "datetime" ? formatDateTime(value) : (value ?? "–");
    if (field.name === "id") {
      // The UUID of the document, with a button to copy it once it was saved
      return h(
        "div",
        {},
        h("dt", {}, "UUID (read-only)", doc ? copyButton(String(text), { label: "Copy UUID" }) : null),
        h("dd", { class: "mono" }, doc ? String(text) : "Set when saved"),
      );
    }
    const title = fieldTitle(field).replace(/^Date (\w)/, (match, first) => first.toUpperCase());
    return h("div", {}, h("dt", {}, title), h("dd", {}, doc ? String(text) : "Set when saved"));
  });
  rows.push(h("div", {}, h("dt", {}, "Collection"), h("dd", { class: "mono" }, collection.collection)));
  return h(
    "section",
    { class: "card config-panel", aria: { label: "Document" } },
    h("h2", {}, "Document"),
    h("dl", { class: "config-dl" }, rows),
  );
}

/** The summary box of validation errors. `entries` are {path, message, control}. */
export function summaryBox(box, title, entries, note = null) {
  box.hidden = false;
  box.replaceChildren(
    h("h2", {}, title),
    ...(note ? [h("p", { class: "config-summary__note" }, note)] : []),
    h(
      "ul",
      { class: "config-summary__list" },
      entries.map((entry) =>
        h(
          "li",
          {},
          entry.control
            ? h(
                "button",
                { type: "button", class: "link-button mono", on: { click: () => entry.control.focus() } },
                entry.path,
              )
            : h("span", { class: "mono" }, entry.path),
          `: ${entry.message}`,
        ),
      ),
    ),
  );
}
