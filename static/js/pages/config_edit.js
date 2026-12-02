/**
 * The editor of one configuration document (templates/web/config_edit.html). Without a document id a new document is
 * created.
 *
 * The form is generated from the collection's form descriptors (config/form.js). The side panel shows the server
 * managed fields, the validation errors of the last save and a live JSON preview of the document, which can also be
 * edited as raw JSON.
 */

import { ApiError, getJSON, loginRedirect, sendJSON } from "../lib/api.js";
import { clear, h, icon } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";
import { findCollection, hasHint, readOnlyFields, referencedSlugs } from "../config/descriptors.js";
import { applyClientErrors, applyErrors } from "../config/errors.js";
import { buildForm, clearMarks, markControl } from "../config/form.js";
import { krakenNodeIds } from "../config/nodes.js";
import { fieldTitle } from "../config/present.js";
import { collectionUrl } from "../config/urls.js";

/** "Tinkerforge sensors" -> "tinkerforge sensor" */
export function singular(label) {
  return label.toLowerCase().replace(/s$/, "");
}

/** The side panel "Document": the read-only fields and the MongoDB collection. */
export function documentPanel(collection, doc) {
  const rows = readOnlyFields(collection.form).map((field) => {
    const value = doc ? doc[field.name] : null;
    const text = field.widget === "datetime" ? formatDateTime(value) : (value ?? "–");
    const title = field.name === "id" ? "id (read-only)" : fieldTitle(field).replace(/^Date (\w)/, (match, first) => first.toUpperCase());
    return h("div", {}, h("dt", {}, title), h("dd", { class: field.widget === "uuid" ? "mono" : null }, doc ? String(text) : "Set when saved"));
  });
  rows.push(h("div", {}, h("dt", {}, "Collection"), h("dd", { class: "mono" }, collection.collection)));
  return h("section", { class: "card config-panel", aria: { label: "Document" } }, h("h2", {}, "Document"), h("dl", { class: "config-dl" }, rows));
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
            ? h("button", { type: "button", class: "link-button mono", on: { click: () => entry.control.focus() } }, entry.path)
            : h("span", { class: "mono" }, entry.path),
          `: ${entry.message}`,
        ),
      ),
    ),
  );
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

async function loadReferences(collection, root, fetchFn) {
  const references = {};
  for (const slug of referencedSlugs(collection.form)) {
    try {
      references[slug] = (await getJSON(collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug), { fetchFn })).documents;
    } catch {
      references[slug] = [];
    }
  }
  return references;
}

async function loadNodeIds(collection, root, fetchFn) {
  if (!hasHint(collection.form, "kraken-node-id") || !root.dataset.graphUrl) {
    return [];
  }
  try {
    return krakenNodeIds(await getJSON(root.dataset.graphUrl, { fetchFn }));
  } catch {
    return [];
  }
}

/** Load and render the editor. Returns the editor state (for tests) or null if loading failed. */
export async function mount(
  root,
  { fetchFn = globalThis.fetch, location = globalThis.location, confirm = globalThis.confirm, document: doc = globalThis.document } = {},
) {
  const { slug, docId, listUrl } = root.dataset;
  const canEdit = root.dataset.canEdit === "true";
  const docUrl = docId ? `${root.dataset.collectionUrl}${docId}/` : null;
  const failed = (error) => {
    if (error instanceof ApiError && error.status === 401) {
      loginRedirect(location);
      return true;
    }
    return false;
  };

  clear(root).append(h("p", { class: "muted config-loading" }, "Loading …"));
  let collection;
  let documentData = null;
  let references;
  let nodeIds;
  try {
    const schema = await getJSON(root.dataset.schemaUrl, { fetchFn });
    collection = findCollection(schema, slug);
    documentData = docUrl ? await getJSON(docUrl, { fetchFn }) : null;
    [references, nodeIds] = await Promise.all([loadReferences(collection, root, fetchFn), loadNodeIds(collection, root, fetchFn)]);
  } catch (error) {
    if (!failed(error)) {
      clear(root).append(h("div", { class: "alert alert--error", role: "alert" }, icon("warning"), h("span", {}, error.message)));
    }
    return null;
  }

  const state = { collection, doc: documentData, form: null, raw: false };
  const title = () => (state.doc ? state.doc.label || "(no label)" : `New ${singular(collection.label)}`);
  const heading = h("h1", {}, title());
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const status = h("span", { class: "config-status", role: "status" });
  const summary = h("section", { class: "config-summary", aria: { live: "polite" }, hidden: true });
  const formSlot = h("div", { class: "config-form-slot" });
  const preview = h("pre", { class: "config-json__preview" });
  const rawInput = h("textarea", { class: "input input--mono config-json__raw", rows: 18, spellcheck: "false", aria: { label: "Raw JSON of the document" }, hidden: true });
  const rawError = h("span", { class: "field__error", hidden: true });
  const panelSlot = h("div", {});

  const showAlert = (message) => {
    alert.hidden = false;
    alert.replaceChildren(icon("warning"), h("span", {}, message));
  };
  const resetMessages = () => {
    alert.hidden = true;
    summary.hidden = true;
    status.textContent = "";
    clearMarks(formSlot);
  };
  const updatePreview = () => {
    preview.textContent = JSON.stringify(state.form.read().value, null, 2);
  };
  const renderForm = (value) => {
    state.form = buildForm(collection, value, { readOnly: !canEdit, references, nodeIds, onChange: updatePreview });
    formSlot.replaceChildren(state.form.el);
    panelSlot.replaceChildren(documentPanel(collection, state.doc));
    updatePreview();
  };

  /** Switch between the form and raw JSON editing. Returns false if the raw JSON could not be parsed. */
  const setRaw = (raw) => {
    if (raw) {
      rawInput.value = JSON.stringify(state.form.read().value, null, 2);
    } else {
      let value;
      try {
        value = JSON.parse(rawInput.value);
        if (!value || typeof value !== "object" || Array.isArray(value)) {
          throw new Error("The document must be a JSON object");
        }
      } catch (error) {
        rawError.hidden = false;
        rawError.textContent = `Invalid JSON: ${error.message}`;
        return false;
      }
      renderForm({ ...value, _invalid: undefined });
    }
    state.raw = raw;
    rawError.hidden = true;
    rawInput.hidden = !raw;
    preview.hidden = raw;
    rawToggle.setAttribute("aria-pressed", String(raw));
    rawToggle.textContent = raw ? "Back to form" : "Edit raw";
    formSlot.querySelector(".config-form__lock").disabled = raw;
    return true;
  };
  const rawToggle = h("button", { type: "button", class: "button button--small config-json__toggle", aria: { pressed: "false" }, on: { click: () => setRaw(!state.raw) } }, "Edit raw");

  const handleSaveError = (error) => {
    if (failed(error)) {
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      const entries = applyErrors(state.form, error.details);
      summaryBox(summary, plural(entries.length, "validation error"), entries);
    } else if (error instanceof ApiError && error.status === 409) {
      const fields = error.details?.fields ?? [];
      const entries = fields.map((name) => {
        const control = state.form.locate([name]);
        const message = `Must be unique: another document has the same ${fields.join(" and ")}`;
        if (control) {
          markControl(control, message);
        }
        return { path: name, message: "already used by another document", control };
      });
      summaryBox(summary, "Duplicate", entries, error.message);
    } else {
      showAlert(error.message);
    }
  };

  const save = async () => {
    if (state.raw && !setRaw(false)) {
      return null;
    }
    resetMessages();
    const { value, errors } = state.form.read();
    if (errors.length) {
      summaryBox(summary, plural(errors.length, "validation error"), applyClientErrors(errors));
      errors[0].control.focus();
      return null;
    }
    saveButton.disabled = true;
    let saved = null;
    try {
      saved = state.doc ? await sendJSON(docUrl, "PUT", value, { fetchFn, doc }) : await sendJSON(root.dataset.collectionUrl, "POST", value, { fetchFn, doc });
    } catch (error) {
      handleSaveError(error);
    }
    saveButton.disabled = false;
    if (!saved) {
      return null;
    }
    if (!state.doc) {
      location.assign(`${listUrl}${saved.id}/`);
      return saved;
    }
    state.doc = saved;
    renderForm(saved);
    heading.textContent = title();
    status.textContent = "Saved";
    return saved;
  };

  const remove = async () => {
    if (!confirm(`Delete "${title()}"? This cannot be undone.`)) {
      return false;
    }
    resetMessages();
    try {
      await sendJSON(docUrl, "DELETE", undefined, { fetchFn, doc });
    } catch (error) {
      if (!failed(error)) {
        showAlert(error.message);
      }
      return false;
    }
    location.assign(listUrl);
    return true;
  };

  const saveButton = h("button", { type: "button", class: "button button--primary config-save", on: { click: save } }, "Save");
  const deleteButton = state.doc ? h("button", { type: "button", class: "button button--danger config-delete", on: { click: remove } }, "Delete") : null;
  const actions = h(
    "div",
    { class: "config-actions" },
    status,
    canEdit ? deleteButton : null,
    h("a", { class: "button config-cancel", href: listUrl }, canEdit ? "Cancel" : "Back to list"),
    canEdit ? saveButton : null,
  );
  const jsonPanel = h(
    "section",
    { class: "config-json", aria: { label: "JSON" } },
    h("div", { class: "config-json__head" }, h("h2", {}, "JSON"), canEdit ? rawToggle : null),
    preview,
    rawInput,
    rawError,
  );

  renderForm(state.doc);
  clear(root).append(
    h("div", { class: "page-head config-head" }, heading, actions),
    alert,
    h("div", { class: "split" }, h("div", { class: "split__main" }, formSlot), h("aside", { class: "split__side", aria: { label: "Document details" } }, panelSlot, summary, jsonPanel)),
  );
  const crumb = doc.querySelector(".breadcrumbs__item--current");
  if (crumb && state.doc) {
    crumb.textContent = title();
  }
  if (state.doc?._invalid) {
    const entries = applyErrors(state.form, state.doc._invalid);
    summaryBox(summary, plural(entries.length, "validation error"), entries, "The stored document does not match the current schema. The daemon skips it until it is fixed.");
  }
  Object.assign(state, { save, remove, setRaw, summary, alert, preview, rawInput, rawError, rawToggle, heading, status, saveButton });
  return state;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("config-edit");
  return root ? mount(root) : null;
}

autoMount();
