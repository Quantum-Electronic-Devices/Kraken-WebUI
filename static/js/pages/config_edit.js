/**
 * The editor of one configuration document (templates/web/config_edit.html). Without a document id a new document is
 * created.
 *
 * The form is generated from the collection's form descriptors (config/form.js). The side panel shows the server
 * managed fields, the validation errors of the last save and a live JSON preview of the document, which can also be
 * edited as raw JSON.
 *
 * This module builds the page and connects its parts: the data it loads (config/editor_data.js), the changes someone
 * else makes meanwhile (config/live_changes.js), saving and deleting (config/editor_requests.js), the JSON panel
 * (config/json_panel.js), the state of the databases (config/database_status.js) and the small parts of the side panel
 * (config/editor_panels.js).
 */

import { handleAuthError } from "../lib/api.js";
import { confirmDialog } from "../lib/confirm_dialog.js";
import { resolveText, statusSetter } from "../lib/conflicts.js";
import { clear, h, setAlert } from "../lib/dom.js";
import { plural } from "../lib/format.js";
import { changedFields } from "../lib/merge.js";
import { guardUnload, onPageRestore } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { deviceTypeOf } from "../config/channels.js";
import { copyDataDb, hasDataDbField } from "../config/data_db.js";
import { DatabaseStatus } from "../config/database_status.js";
import { hasHint } from "../config/descriptors.js";
import { deviceChoices, loadEditorData, nodeChoices, prefillOf, withDeviceId } from "../config/editor_data.js";
import { documentPanel, hiddenAlert, summaryBox } from "../config/editor_panels.js";
import { EditorRequests } from "../config/editor_requests.js";
import { applyErrors } from "../config/errors.js";
import { buildForm, clearMarks } from "../config/form.js";
import { JsonPanel } from "../config/json_panel.js";
import { LiveChanges } from "../config/live_changes.js";
import { setKnownNodes } from "../config/nodes.js";
import { openConfigStream } from "../config/stream.js";

class ConfigEditor {
  /** `data` is the result of loadEditorData(), `docUrl` the API URL of the document (null for a new one). */
  constructor(root, docUrl, data, deps) {
    const { slug, docId, listUrl } = root.dataset;
    Object.assign(this, { root, docUrl, deps, slug, docId, listUrl });
    this.canEdit = root.dataset.canEdit === "true";
    this.collection = data.collection;
    this.doc = data.document;
    this.references = data.references;
    this.graphNodeIds = data.graphNodeIds;
    this.devices = data.devices;
    this.liveDevices = data.liveDevices;
    // The id of a new LabNode config is the uuid of the LabNode: it is entered (or given by the link) in the form
    this.formCollection = !this.doc && this.collection.id_from_device ? withDeviceId(this.collection) : this.collection;
    this.thing = this.collection.item;
    this.form = null;
    this.base = null; // the form value of `doc`, the version the edits started from
    this.leaving = false; // the own save or deletion leaves the page, nothing is lost
    this.build();
  }

  // ---- DOM ----

  build() {
    const { root, canEdit, deps } = this;
    this.heading = h("h1", {}, this.title);
    this.alert = hiddenAlert("error");
    this.status = h("span", { class: "config-status", role: "status" });
    this.setStatus = statusSetter(this.status, "config-status", deps);
    this.summary = h("section", { class: "config-summary", aria: { live: "polite" }, hidden: true });
    this.formSlot = h("div", { class: "config-form-slot" });
    this.panelSlot = h("div", {});
    this.json = new JsonPanel({ ...deps, canEdit, onToggle: () => this.toggleRaw() });
    this.databases = new DatabaseStatus({
      configured: root.dataset.dataDb !== "false",
      // The error of a failed save or delete (read-only or offline database) is outdated
      onWritable: () => (this.alert.hidden = true),
    });
    this.databases.read(this.doc);
    this.changes = new LiveChanges(this);
    this.requests = new EditorRequests(this);
    this.saveButton = h(
      "button",
      { type: "button", class: "button button--primary config-save", on: { click: () => this.requests.save() } },
      "Save",
    );
    this.deleteButton = h(
      "button",
      { type: "button", class: "button button--danger config-delete", on: { click: () => this.requests.remove() } },
      "Delete",
    );
    // The values of a new document given by the link that opened the page, e.g. for a device without a config
    const prefill = this.doc ? {} : prefillOf(this.collection, deps.location.search);
    this.renderForm(this.doc ?? (Object.keys(prefill).length ? prefill : null));
    this.base = this.form.read().value;
    const actions = h(
      "div",
      { class: "config-actions" },
      this.status,
      canEdit && this.doc ? this.deleteButton : null,
      h("a", { class: "button config-cancel", href: this.listUrl }, canEdit ? "Cancel" : "Back to list"),
      canEdit ? this.saveButton : null,
    );
    clear(root).append(
      h(
        "div",
        { class: "page-head config-head" },
        h("div", { class: "config-head__title" }, this.heading, this.changes.note),
        actions,
      ),
      this.changes.deletedAlert,
      this.databases.configDbAlert,
      this.databases.dataDbAlert,
      this.changes.banner,
      this.alert,
      h(
        "div",
        { class: "split" },
        h("div", { class: "split__main" }, this.formSlot),
        h(
          "aside",
          { class: "split__side", aria: { label: "Document details" } },
          this.panelSlot,
          this.summary,
          this.json.el,
        ),
      ),
    );
    this.showTitle();
    if (this.doc?._invalid) {
      this.showErrors(
        applyErrors(this.form, this.doc._invalid),
        "The stored document does not match the current schema. The daemon skips it until it is fixed.",
      );
    }
  }

  get title() {
    return this.doc ? this.doc.label || "(no label)" : `New ${this.thing}`;
  }

  showTitle() {
    const { doc } = this.deps;
    this.heading.textContent = this.title;
    const crumb = doc.querySelector(".breadcrumbs__item--current");
    if (crumb && this.doc) {
      crumb.textContent = this.title;
    }
    // The tab title follows the breadcrumbs, most specific first, like the server renders it
    const crumbs = [...doc.querySelectorAll(".breadcrumbs__item")].map((item) => item.textContent);
    doc.title = [...crumbs.reverse(), "Kraken"].join(" | ");
  }

  /** Show the server managed fields of the document in the side panel. */
  showDocument() {
    this.panelSlot.replaceChildren(documentPanel(this.formCollection, this.doc));
  }

  // ---- Messages ----

  showAlert(message) {
    setAlert(this.alert, message);
  }

  showSummary(title, entries, note = null) {
    summaryBox(this.summary, title, entries, note);
  }

  /** Show validation errors, the entries of applyErrors(), in the summary. */
  showErrors(entries, note = null) {
    this.showSummary(plural(entries.length, "validation error"), entries, note);
  }

  resetMessages() {
    this.alert.hidden = true;
    this.summary.hidden = true;
    this.setStatus("");
    clearMarks(this.formSlot);
  }

  /** Show the "session expired" notice if this is the reason of an error. Returns whether it is. */
  unauthorized(error) {
    return handleAuthError(error, this.deps.location);
  }

  /** Update the buttons and the status after a change of the conflicts, a deletion or a request. */
  refresh() {
    const { changes } = this;
    this.saveButton.disabled = changes.blocked;
    if (changes.deleted) {
      this.deleteButton.disabled = true; // Greyed out like "Save": there is nothing left to delete
    }
    const count = changes.conflicts.size;
    if (count) {
      this.setStatus(resolveText(count), "warning");
    } else if (changes.pending) {
      this.setStatus("Fix the raw JSON to compare the changes", "warning");
    } else if (this.status.classList.contains("config-status--warning")) {
      this.setStatus("");
    }
    changes.mergeNote.setConflicts(count);
  }

  // ---- Form ----

  formOptions() {
    return {
      readOnly: !this.canEdit,
      references: this.references,
      nodeIds: nodeChoices(this.graphNodeIds),
      devices: this.devices,
      dataDb: this.databases.sections(),
      settingsUrl: this.root.dataset.settingsUrl || null,
      channelNames: Boolean(this.collection.device_types),
    };
  }

  /** The form value of a document: compared with the current form value, defaults and normalisation apply alike. */
  normalize(value) {
    return buildForm(this.formCollection, value, this.formOptions()).read().value;
  }

  renderForm(value) {
    this.form = buildForm(this.formCollection, value, {
      ...this.formOptions(),
      channels: this.channelsOf(value),
      onChange: () => this.updatePreview(),
    });
    this.formSlot.replaceChildren(this.form.el);
    this.showDocument();
    this.changes.showConflicts();
    this.updatePreview();
  }

  /** The device type of the device of a form value, if it is online: it names the channels (config/channels.js). */
  channelsOf(value) {
    return deviceTypeOf(this.collection, this.liveDevices, { ...value, id: value?.id ?? this.doc?.id });
  }

  updatePreview() {
    const { value } = this.form.read();
    this.json.show(value);
    // The UID of a Tinkerforge device may have been changed
    this.form.setChannels(this.channelsOf(value));
  }

  /** Show the document as it was saved. */
  showSaved(saved) {
    const { databases } = this;
    const { available } = databases.dataDb;
    this.doc = saved;
    databases.read(saved);
    this.renderForm(saved);
    databases.showDataDbAlert();
    this.base = this.form.read().value;
    this.changes.banner.hidden = true;
    this.showTitle();
    const database = databases.dataDb.message ? "database" : "sensor data database";
    if (available && !databases.dataDb.available) {
      this.setStatus(`Saved without the database settings: the ${database} is unavailable`, "warning");
    } else {
      this.setStatus("Saved");
    }
  }

  /** "Discard mine, load theirs": show the current version of the document, dropping all edits. */
  discard() {
    this.changes.discard();
    if (this.json.raw) {
      this.json.fill({});
      this.setRaw(false);
    }
    this.resetMessages();
    this.renderForm(this.doc);
    this.base = this.form.read().value;
    this.showTitle();
    this.changes.banner.hidden = true;
    this.refresh();
  }

  /** Switch between the form and raw JSON editing. Returns false if the raw JSON could not be parsed. */
  setRaw(raw) {
    if (raw) {
      this.json.fill(this.form.read().value);
    } else {
      const value = this.json.parse();
      if (!value) {
        return false;
      }
      // The raw JSON has no database sections: keep those of the form (edited, else as loaded)
      this.renderForm(
        copyDataDb(copyDataDb({ ...value, _invalid: undefined }, this.doc), this.form.read().value, this.doc),
      );
    }
    this.json.setRaw(raw);
    this.formSlot.querySelector(".config-form__lock").disabled = raw;
    return true;
  }

  /** The "Edit raw" / "Back to form" button. A change that waited for the raw JSON is merged once it parses. */
  toggleRaw() {
    if (this.setRaw(!this.json.raw) && !this.json.raw) {
      this.changes.applyPending();
    }
  }

  /**
   * Whether leaving the page would lose edits: the form differs from the version the edits started from, or the raw
   * JSON was edited. Not after the own save or deletion, which leave the page.
   */
  hasChanges() {
    if (!this.canEdit || this.leaving) {
      return false;
    }
    const { changes, removed } = changedFields(this.base, this.form.read().value);
    return removed.length > 0 || Object.keys(changes).length > 0 || this.json.differs(this.base);
  }

  // ---- Live updates ----

  /** Subscribe to the streams of the socket of the page and guard the edits when it is left. */
  start() {
    const { socket, win } = this.deps;
    if (socket) {
      this.subscribe(socket);
    }
    if (this.doc) {
      const { changes } = this;
      openConfigStream(socket, {
        onStatus: (status) => changes.onStatus(status),
        onChange: (change) => changes.onChange(change),
        onRows: (id) => changes.onRows(id),
        onReset: () => changes.reload(),
      });
      // After the back button the browser may show the document as it was left: load it again and merge the changes
      onPageRestore(() => changes.reload(), win);
    }
    this.unloadHandler = guardUnload(win, () => this.hasChanges());
  }

  subscribe(socket) {
    const { collection } = this;
    if (this.canEdit) {
      socket.subscribe("configdb", (status) => this.databases.setConfigDb(status));
    }
    if (hasDataDbField(collection.form)) {
      socket.subscribe("datadb", (status) => this.onDataDb(status));
    }
    // The devices without a config to choose the device of a new config from are updated live, keeping the chosen one
    if (!this.doc && collection.id_from_device) {
      socket.subscribe("devices", (data) => {
        this.devices = deviceChoices(collection, data);
        this.form.setDevices(this.devices);
      });
    }
    // The device types that name the channels are updated live, keeping the keys
    if (collection.device_types) {
      socket.subscribe("devices", (data) => {
        this.liveDevices = data.devices ?? [];
        this.form.setChannels(this.channelsOf(this.form.read().value));
      });
    }
    // The names of the Kraken nodes and new nodes are updated live, keeping the chosen node
    if (hasHint(collection.form, "kraken-node-id")) {
      socket.subscribe("devices", (data) => {
        setKnownNodes(data.nodes);
        this.form.setNodeIds(nodeChoices(this.graphNodeIds));
      });
    }
  }

  /** The status of the sensor data database changed: lock or unlock the database sections, keeping their values. */
  onDataDb(status) {
    this.databases.dataDbLive = status;
    this.form.setDataDb(this.databases.sections());
    if (this.doc) {
      this.base = this.normalize(this.doc);
    }
    this.databases.showDataDbAlert();
    this.updatePreview();
  }
}

/** Load and render the editor. Returns the ConfigEditor (for tests) or null if loading failed. */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    confirmDelete = (content) => confirmDialog({ ...content, doc }),
    document: doc = globalThis.document,
    now = () => Date.now(),
    clipboard = globalThis.navigator?.clipboard,
    setTimeoutFn = globalThis.setTimeout,
    clearTimeoutFn = globalThis.clearTimeout,
    window: win = globalThis.window,
    socket = sharedSocket(doc),
  } = {},
) {
  const deps = { fetchFn, location, confirmDelete, doc, now, clipboard, setTimeoutFn, clearTimeoutFn, win, socket };
  const docUrl = root.dataset.docId ? `${root.dataset.collectionUrl}${root.dataset.docId}/` : null;
  clear(root).append(h("p", { class: "muted config-loading" }, "Loading …"));
  const data = await loadEditorData(root, docUrl, deps);
  if (!data) {
    return null;
  }
  const editor = new ConfigEditor(root, docUrl, data, deps);
  editor.start();
  return editor;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("config-edit");
  return root ? mount(root) : null;
}

autoMount();
