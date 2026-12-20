/**
 * The editor of one configuration document (templates/web/config_edit.html). Without a document id a new document is
 * created.
 *
 * The form is generated from the collection's form descriptors (config/form.js). The side panel shows the server
 * managed fields, the validation errors of the last save and a live JSON preview of the document, which can also be
 * edited as raw JSON.
 *
 * Live updates: the page subscribes to the change stream of the configuration database (config/stream.js). Saves send
 * `If-Match` with the revision the editor started from (`state.doc._revision`). When someone else changes the document,
 * the fields the user did not touch are updated in place, fields both changed are shown as conflicts that must be
 * resolved before saving, and a banner explains what happened. A 412 on save is handled like such a change.
 *
 * Saving works like on the settings page (pages/admin_settings.js): only the top level fields that differ from the
 * version the edits started from are sent, as a `PATCH`, and nothing is sent if nothing changed. The whole document is
 * sent (`PUT`) only if a field was removed, which a `PATCH` cannot do, or if the stored document is invalid: the form
 * shows it repaired. A new document is created with all its fields (`POST`).
 */

import { ApiError, getJSON, handleAuthError, ifMatch, sendJSON } from "../lib/api.js";
import { copyButton, copyText } from "../lib/clipboard.js";
import { clear, h, icon } from "../lib/dom.js";
import { formatDateTime, plural, sentenceSubject } from "../lib/format.js";
import { guardUnload, onPageRestore } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { loadPage } from "../lib/retry.js";
import { findCollection, hasHint, readOnlyFields, referencedSlugs } from "../config/descriptors.js";
import { applyClientErrors, applyErrors, locText } from "../config/errors.js";
import {
  DATA_DB_AVAILABLE,
  buildForm,
  clearMarks,
  copyDataDb,
  hasDataDbField,
  keepDataDb,
  markControl,
  withoutDataDb,
} from "../config/form.js";
import { NO_CHANGES, bannerSummary, changedFields, displayValue, sameValue, threeWay } from "../config/merge.js";
import { conflictBox, markUpdated, mergeBanner, resolveText, statusSetter } from "../config/merge_ui.js";
import { knownNodeIds, krakenNodeIds, loadKnownNodes, setKnownNodes } from "../config/nodes.js";
import { fieldTitle } from "../config/present.js";
import { DISCOVERED_KINDS, unconfiguredDevices } from "../config/unconfigured.js";
import { deviceTypeOf } from "../config/channels.js";
import { formatUid } from "../topology/model.js";
import { clockTime, openConfigStream } from "../config/stream.js";
import { collectionUrl } from "../config/urls.js";
import { deleteDialog, hostDeleteEffects } from "../config/delete_question.js";
import { ALTERNATIVE, confirmDialog } from "../lib/confirm_dialog.js";

/**
 * The values of a new document given in the query of the page: `uid` (the uid of a device without a config) and `id`
 * (the uuid of the device, if the collection finds its documents by it), see config/unconfigured.js.
 */
export function prefillOf(collection, search) {
  const query = new URLSearchParams(search);
  const prefill = {};
  if (/^\d+$/.test(query.get("uid") ?? "")) {
    prefill.uid = Number(query.get("uid"));
  }
  const id = query.get("id");
  if (collection.id_from_device && id) {
    prefill.id = id;
  }
  return prefill;
}

/**
 * The collection with an editable, required id, for a new document of a collection that finds its documents by the
 * uuid of their device (`id_from_device`, e.g. a LabNode): the id must be the uuid of the device.
 */
export function withDeviceId(collection) {
  const field = (desc) =>
    desc.name === "id"
      ? {
          ...desc,
          read_only: false,
          required: true,
          hint: "device-uuid",
          description: "The UUID of the device. The daemon finds the config by it.",
        }
      : desc;
  return { ...collection, form: { ...collection.form, fields: collection.form.fields.map(field) } };
}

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

/** The name of whoever changed the document if the server does not know it (written outside the web UI). */
export const OUTSIDE = "someone outside the web UI";
/** The name of whoever changed the document if it is unknown (412 or reload without user). */
export const SOMEONE = "someone";
/** The name the server sends for a user of the web UI who changed the document and was deleted since. */
export const DELETED_USER = "a deleted user";

// The texts of the merge, shared with the service settings (config/merge.js)
export { bannerSummary, displayValue };

async function loadReferences(collection, root, fetchFn) {
  const references = {};
  for (const slug of referencedSlugs(collection.form)) {
    try {
      references[slug] = (
        await getJSON(collectionUrl(root.dataset.collectionUrl, root.dataset.slug, slug), { fetchFn })
      ).documents;
    } catch {
      references[slug] = [];
    }
  }
  return references;
}

/** That a database is read-only, with the reason if the server sends it: only admins get it. */
const readOnlyText = (database, reason) => `The ${database} is read-only${reason ? `: ${reason}` : "."}`;

/** That the sensor data database is offline: the server sends users who are no admins the `message` for it. */
const offlineText = (status) => status?.message ?? "The sensor data database is offline.";

/**
 * The Kraken nodes to choose from: the nodes of the hosts in the graph (`graphIds`) and the nodes that published their
 * status, e.g. a new node that serves no host yet. The node dropdown sorts them by name, see nodeInput() of
 * config/form.js.
 */
function nodeChoices(graphIds) {
  const seen = new Set(graphIds.map((id) => id.toLowerCase()));
  return [...graphIds, ...knownNodeIds().filter((id) => !seen.has(id.toLowerCase()))];
}

/**
 * The devices of the kind of `collection` that a host found without a config, to choose the device of a new config
 * from (see deviceInput() of config/form.js): [{uuid, uid, text}].
 */
export function deviceChoices(collection, data) {
  const subkind = DISCOVERED_KINDS[collection.slug];
  return unconfiguredDevices(data, subkind)
    .filter(({ device }) => device.device_uuid)
    .map(({ device, host }) => ({
      uuid: device.device_uuid,
      uid: device.uid,
      text: [
        device.driver || "Unknown device",
        `UID ${formatUid(device.uid, subkind)}`,
        host.label || host.host_uuid,
      ].join(" · "),
    }));
}

/**
 * Load the live devices (GET /api/live/devices/): the devices without a config, for a new config of a collection that
 * finds its documents by the device uuid, and the types of the devices, that name the channels (config/channels.js).
 * Null if neither is needed or the devices could not be loaded: "Other…" still takes the UUID, the sids are shown.
 */
async function loadDevices(collection, root, fetchFn, isNew) {
  if (!((isNew && collection.id_from_device) || collection.device_types) || !root.dataset.devicesUrl) {
    return null;
  }
  try {
    return await getJSON(root.dataset.devicesUrl, { fetchFn });
  } catch {
    return null;
  }
}

/** Load the ids of the Kraken nodes of the hosts in the graph, and the names of the nodes as well. */
async function loadGraphNodeIds(collection, root, fetchFn) {
  if (!hasHint(collection.form, "kraken-node-id")) {
    return [];
  }
  const graphIds = async () => {
    if (!root.dataset.graphUrl) {
      return [];
    }
    try {
      return krakenNodeIds(await getJSON(root.dataset.graphUrl, { fetchFn }));
    } catch {
      return [];
    }
  };
  const [ids] = await Promise.all([graphIds(), loadKnownNodes(root.dataset.devicesUrl, { fetchFn })]);
  return ids;
}

/** Load and render the editor. Returns the editor state (for tests) or null if loading failed. */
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
  const { slug, docId, listUrl } = root.dataset;
  const canEdit = root.dataset.canEdit === "true";
  // Whether a sensor data database is configured. The status of a stored sensor comes with it (`_data_db`).
  const configured = root.dataset.dataDb !== "false";
  const dataDbOf = (value) => value?._data_db ?? { ...DATA_DB_AVAILABLE, available: configured, configured };
  const settingsUrl = root.dataset.settingsUrl || null;
  const docUrl = docId ? `${root.dataset.collectionUrl}${docId}/` : null;
  const failed = (error) => handleAuthError(error, location);

  clear(root).append(h("p", { class: "muted config-loading" }, "Loading …"));
  let collection;
  let documentData = null;
  let references;
  let graphNodeIds;
  let devices;
  // The live devices of GET /api/live/devices/, for the device types that name the channels
  let liveDevices = [];
  // While the configuration database or the server is unavailable, the load is retried (lib/retry.js)
  const loaded = await loadPage(
    async () => {
      const schema = await getJSON(root.dataset.schemaUrl, { fetchFn });
      try {
        collection = findCollection(schema, slug);
      } catch (error) {
        throw new ApiError(error.message, 404); // not retried
      }
      documentData = docUrl ? await getJSON(docUrl, { fetchFn }) : null;
      let live;
      [references, graphNodeIds, live] = await Promise.all([
        loadReferences(collection, root, fetchFn),
        loadGraphNodeIds(collection, root, fetchFn),
        loadDevices(collection, root, fetchFn, !docUrl),
      ]);
      devices = live && !docUrl && collection.id_from_device ? deviceChoices(collection, live) : [];
      liveDevices = live?.devices ?? [];
      return true;
    },
    { root, subject: "configuration", doc, location, setTimeoutFn },
  );
  if (!loaded) {
    return null;
  }

  // dataDb: whether the database sections were read with the document (`_data_db`); dataDbLive: the status pushed by
  // the server (service/datapool.py), null until it arrives. The sections are greyed out unless both are available.
  const state = {
    collection,
    doc: documentData,
    form: null,
    raw: false,
    dataDb: dataDbOf(documentData),
    dataDbLive: null,
  };
  // base: the form value of state.doc (the version the edits started from); conflicts: field name -> {value, name,
  // box}; pending: a change that arrived while the raw JSON could not be parsed; queue: events received while saving;
  // leaving: the own save or deletion leaves the page, nothing is lost.
  const live = {
    base: null,
    leaving: false,
    conflicts: new Map(),
    pending: null,
    deleted: false,
    saving: false,
    queue: [],
    stream: null,
  };
  // The values of a new document given by the link that opened the page, e.g. for a device without a config
  const prefill = state.doc ? {} : prefillOf(collection, location.search);
  // The id of a new LabNode config is the uuid of the LabNode: it is entered (or given by the link) in the form
  const formCollection = !state.doc && collection.id_from_device ? withDeviceId(collection) : collection;
  const thing = collection.item;
  const title = () => (state.doc ? state.doc.label || "(no label)" : `New ${thing}`);
  const heading = h("h1", {}, title());
  const liveNote = h("p", { class: "config-live-note", hidden: true });
  const mergeNote = mergeBanner("config", {
    onReview: () => [...live.conflicts.keys()].map((key) => state.form.control(key))[0].focus(),
    onDiscard: () => discard(),
  });
  const banner = mergeNote.el;
  const deletedAlert = h("div", { class: "alert alert--error config-deleted", role: "alert", hidden: true });
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const status = h("span", { class: "config-status", role: "status" });
  const summary = h("section", { class: "config-summary", aria: { live: "polite" }, hidden: true });
  const formSlot = h("div", { class: "config-form-slot" });
  const preview = h("pre", { class: "config-json__preview" });
  const rawInput = h("textarea", {
    class: "input input--mono config-json__raw",
    rows: 18,
    spellcheck: "false",
    aria: { label: "Raw JSON of the document" },
    hidden: true,
  });
  const rawError = h("span", { class: "field__error", hidden: true });
  const panelSlot = h("div", {});

  const showAlert = (message) => {
    alert.hidden = false;
    alert.replaceChildren(icon("warning"), h("span", {}, message));
  };
  const setStatus = statusSetter(status, "config-status", { setTimeoutFn, clearTimeoutFn });
  const resetMessages = () => {
    alert.hidden = true;
    summary.hidden = true;
    setStatus("");
    clearMarks(formSlot);
  };
  // The JSON of the document as the configuration database stores it: without the database sections of the channels
  const documentJson = () => JSON.stringify(withoutDataDb(state.form.read().value), null, 2);
  /** The device type of the device of a form value, if it is online: it names the channels (config/channels.js). */
  const channelsOf = (value) => deviceTypeOf(collection, liveDevices, { ...value, id: value?.id ?? state.doc?.id });
  const updatePreview = () => {
    const value = withoutDataDb(state.form.read().value);
    preview.textContent = JSON.stringify(value, null, 2);
    // The UID of a Tinkerforge device may have been changed
    state.form.setChannels(channelsOf(value));
  };
  const dbAlert = h("div", { class: "alert alert--warning config-db-alert", role: "alert", hidden: true });
  /** The configuration database is read-only (status "configdb", see configdb/status.py): saving would fail. */
  const configDbAlert = h("div", { class: "alert alert--warning config-configdb-alert", role: "alert", hidden: true });
  let configDbState = null;
  const onConfigDb = (status) => {
    // The error of a failed save or delete (read-only or offline database) is outdated once the database is writable
    // again
    if (status.state === "connected" && configDbState !== "connected") {
      alert.hidden = true;
    }
    configDbState = status.state;
    configDbAlert.hidden = status.state !== "read-only";
    configDbAlert.replaceChildren(
      icon("warning"),
      h("span", {}, `${readOnlyText("configuration database", status.reason)} Changes cannot be saved.`),
    );
  };
  /** The status of the database sections, see buildForm(): locked while the database is offline. */
  const dataDbStatus = () => {
    const live = state.dataDbLive;
    if (!state.dataDb.available || !live || live.connected) {
      return live?.connected && !state.dataDb.available && state.dataDb.configured
        ? {
            ...state.dataDb,
            text: "The sensor data database is online again. Save or reload the page to edit the database settings.",
          }
        : state.dataDb;
    }
    if (!live.configured) {
      return { available: false, configured: false, reason: live.reason };
    }
    if (live.state === "read-only") {
      return {
        available: false,
        configured: true,
        reason: live.reason,
        text: "The sensor data database is read-only. Updating it is locked.",
        tooltip: "Locked while the database is read-only",
      };
    }
    return {
      available: false,
      configured: true,
      reason: live.reason,
      text: `${offlineText(live)} Updating it is locked until it is back.`,
      tooltip: "Locked until the database comes back online",
    };
  };
  const formOptions = () => ({
    readOnly: !canEdit,
    references,
    nodeIds: nodeChoices(graphNodeIds),
    devices,
    dataDb: dataDbStatus(),
    settingsUrl,
    channelNames: Boolean(collection.device_types),
  });
  /** Show the alert while the database is offline or read-only, but its sections were read with the document. */
  const showDbAlert = () => {
    const live = state.dataDbLive;
    dbAlert.hidden = !(state.dataDb.available && live && !live.connected);
    const text =
      live?.state === "read-only"
        ? `${readOnlyText("sensor data database", live.reason)} ` +
          "Updating it is locked; the other changes can still be saved."
        : `${offlineText(live)} ` + "Updating it is locked until it is back; the other changes can still be saved.";
    dbAlert.replaceChildren(icon("warning"), h("span", {}, text));
  };
  /** The status of the sensor data database changed: lock or unlock the database sections, keeping their values. */
  const onDataDb = (status) => {
    state.dataDbLive = status;
    state.form.setDataDb(dataDbStatus());
    if (state.doc) {
      live.base = normalize(state.doc);
    }
    showDbAlert();
    updatePreview();
  };
  /** The form value of a document: compared with the current form value, defaults and normalisation apply alike. */
  const normalize = (value) => buildForm(formCollection, value, formOptions()).read().value;
  const renderForm = (value) => {
    state.form = buildForm(formCollection, value, {
      ...formOptions(),
      channels: channelsOf(value),
      onChange: updatePreview,
    });
    formSlot.replaceChildren(state.form.el);
    panelSlot.replaceChildren(documentPanel(formCollection, state.doc));
    for (const key of live.conflicts.keys()) {
      attachConflict(key);
    }
    updatePreview();
  };
  const showTitle = () => {
    heading.textContent = title();
    const crumb = doc.querySelector(".breadcrumbs__item--current");
    if (crumb && state.doc) {
      crumb.textContent = title();
    }
    // The tab title follows the breadcrumbs, most specific first, like the server renders it
    const crumbs = [...doc.querySelectorAll(".breadcrumbs__item")].map((item) => item.textContent);
    doc.title = [...crumbs.reverse(), "Kraken"].join(" | ");
  };

  // ---- Live updates ----

  /** Save is disabled while conflicts are unresolved, the document was deleted, a change waits for the raw JSON. */
  const blocked = () => live.conflicts.size > 0 || live.deleted || live.pending !== null || live.saving;
  const refresh = () => {
    saveButton.disabled = blocked();
    const count = live.conflicts.size;
    if (count) {
      setStatus(resolveText(count), "warning");
    } else if (live.pending) {
      setStatus("Fix the raw JSON to compare the changes", "warning");
    } else if (status.classList.contains("config-status--warning")) {
      setStatus("");
    }
    mergeNote.setConflicts(count);
  };
  const detachConflict = (key) => {
    const conflict = live.conflicts.get(key);
    if (conflict) {
      conflict.box.remove();
      state.form.control(key).el.classList.remove("config-conflict");
      live.conflicts.delete(key);
    }
  };
  /** Show the conflict box of a field below its control (again, after the form was rebuilt). */
  const attachConflict = (key) => {
    const conflict = live.conflicts.get(key);
    const control = state.form.control(key);
    // The banner was about the conflicts: it goes with the last one
    const resolved = () => {
      banner.hidden ||= live.conflicts.size === 0;
      refresh();
    };
    const useTheirs = () => {
      live.conflicts.delete(key);
      state.form.replace(key, conflict.value);
      resolved();
    };
    const keepMine = () => {
      detachConflict(key);
      resolved();
    };
    conflict.box?.remove();
    conflict.box = conflictBox("config", {
      title: `${conflict.name} set`,
      value: conflict.value,
      onUseTheirs: useTheirs,
      onKeepMine: keepMine,
    });
    control.el.classList.add("config-conflict");
    control.el.append(conflict.box);
  };
  const setConflict = (key, value, name) => {
    if (!state.form.control(key)) {
      // A key the form does not show (only editable as raw JSON): take theirs
      state.form.replace(key, value);
      return;
    }
    live.conflicts.get(key)?.box.remove();
    live.conflicts.set(key, { value, name, box: null });
    attachConflict(key);
  };

  const showBanner = (name, at, counts) =>
    mergeNote.show(
      `${sentenceSubject(name, [OUTSIDE, SOMEONE, DELETED_USER])} changed this ${thing} ` +
        `at ${at} while you were editing.`,
      name,
      counts,
    );

  /**
   * Merge a newer version of the document (from the stream, a 412 or a reload) into the editor. `name` is who changed
   * it, `user` the user name if known, `time` the ISO time of the change (or null for now).
   */
  const applyUpdate = (newer, name, user, time) => {
    // The database sections are not stored in the configuration database: the change stream does not change them
    const theirsDoc = keepDataDb(newer, state.doc);
    const at = clockTime(time, new Date(now()));
    if (state.raw && !setRaw(false)) {
      live.pending = { doc: theirsDoc, name, user, time };
      showBanner(name, at, { raw: true });
      refresh();
      return;
    }
    const theirs = normalize(theirsDoc);
    const mine = state.form.read().value;
    const merge = threeWay(live.base, theirs, mine);
    for (const key of merge.take) {
      detachConflict(key);
      const control = state.form.replace(key, theirsDoc[key]);
      if (control) {
        // The tag goes at the end of the label (or legend)
        markUpdated("config", control.el, control.el.querySelector(":scope > label, :scope > legend").lastChild, user);
      }
    }
    // Both changed it alike, or the user typed in the other version of a conflict
    for (const key of [...merge.same, ...live.conflicts.keys()].filter((name) => sameValue(mine[name], theirs[name]))) {
      detachConflict(key);
    }
    for (const key of merge.conflicts) {
      setConflict(key, theirsDoc[key], user ?? name);
    }
    state.doc = theirsDoc;
    live.base = theirs;
    showTitle();
    panelSlot.replaceChildren(documentPanel(collection, state.doc));
    if (!merge.dirty && !live.conflicts.size) {
      banner.hidden = true;
      setStatus(`Updated by ${user ?? name} at ${at}`, "muted");
    } else {
      showBanner(name, at, { conflicts: live.conflicts.size, taken: merge.take.length });
    }
    refresh();
  };

  const markDeleted = (name, time) => {
    live.deleted = true;
    banner.hidden = true;
    setStatus(""); // e.g. an earlier "Saved": the document is gone
    deletedAlert.hidden = false;
    deletedAlert.replaceChildren(
      icon("warning"),
      h(
        "span",
        {},
        `${sentenceSubject(name, [OUTSIDE, SOMEONE, DELETED_USER])} deleted this ${thing} ` +
          `at ${clockTime(time, new Date(now()))}. ` +
          "It can no longer be saved; copy your changes from the JSON panel if you need them.",
      ),
    );
    if (deleteButton) {
      deleteButton.disabled = true; // Greyed out like "Save": there is nothing left to delete
    }
    refresh();
  };

  /** Reload the document after events may have been missed, and merge it if it changed. */
  const reload = async () => {
    if (live.saving) {
      live.queue.push(reload);
      return;
    }
    let fresh;
    try {
      fresh = await getJSON(docUrl, { fetchFn });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && !live.deleted) {
        markDeleted(SOMEONE, null);
      }
      return;
    }
    if (!live.deleted && fresh._revision !== state.doc._revision) {
      applyUpdate(fresh, SOMEONE, null, null);
    }
  };

  const onChange = (change) => {
    if (change.slug !== slug || change.id !== state.doc.id || live.deleted) {
      return;
    }
    if (live.saving) {
      live.queue.push(() => onChange(change));
      return;
    }
    if (change.op === "delete") {
      markDeleted(change.user ?? OUTSIDE, change.time);
    } else if (change.document && (change.revision ?? change.document._revision) !== state.doc._revision) {
      applyUpdate(change.document, change.user ?? OUTSIDE, change.user, change.time);
    }
  };

  const onStatus = ({ live: isLive, reason }) => {
    liveNote.hidden = Boolean(isLive);
    liveNote.textContent = isLive ? "" : `Live updates unavailable${reason ? `: ${reason}` : ""}`;
  };

  /** "Discard mine, load theirs": show the current version of the document, dropping all edits. */
  const discard = () => {
    if (live.pending) {
      state.doc = live.pending.doc;
      live.pending = null;
    }
    if (state.raw) {
      rawInput.value = "{}";
      setRaw(false);
    }
    live.conflicts.clear();
    resetMessages();
    renderForm(state.doc);
    live.base = state.form.read().value;
    showTitle();
    banner.hidden = true;
    refresh();
  };

  /** Switch between the form and raw JSON editing. Returns false if the raw JSON could not be parsed. */
  const setRaw = (raw) => {
    if (raw) {
      rawInput.value = documentJson();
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
      // The raw JSON has no database sections: keep those of the form (edited, else as loaded)
      renderForm(
        copyDataDb(copyDataDb({ ...value, _invalid: undefined }, state.doc), state.form.read().value, state.doc),
      );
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
  /** The "Edit raw" / "Back to form" button. A change that waited for the raw JSON is merged once it parses. */
  const toggleRaw = () => {
    if (setRaw(!state.raw) && !state.raw && live.pending) {
      const { doc: theirs, name, user, time } = live.pending;
      live.pending = null;
      applyUpdate(theirs, name, user, time);
    }
  };
  const rawToggle = h(
    "button",
    {
      type: "button",
      class: "button button--small config-json__toggle",
      aria: { pressed: "false" },
      on: { click: toggleRaw },
    },
    "Edit raw",
  );

  /** Copy the JSON as shown: the raw text while editing it, else the preview. Returns true on success. */
  let copyReset = null;
  const copy = async () => {
    const copied = await copyText(state.raw ? rawInput.value : preview.textContent, { clipboard, doc });
    copyButton.textContent = copied ? "Copied" : "Copy failed";
    clearTimeoutFn(copyReset);
    copyReset = setTimeoutFn(() => {
      copyButton.textContent = "Copy";
    }, 1500);
    return copied;
  };
  const copyButton = h(
    "button",
    { type: "button", class: "button button--small config-json__copy", aria: { live: "polite" }, on: { click: copy } },
    "Copy",
  );

  const handleSaveError = (error) => {
    if (failed(error)) {
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      const entries = applyErrors(state.form, error.details);
      summaryBox(summary, plural(entries.length, "validation error"), entries);
    } else if (error instanceof ApiError && error.status === 409) {
      const fields = error.details?.fields ?? [];
      // The fields by their own name, e.g. "topic" for the topics of the channels ("channels.topic")
      const names = fields.map((name) => name.split(".").pop());
      // e.g. "enabled hosts": the fields are only unique among these documents
      const among = error.details?.among;
      // Where the value is, if the server knows it, e.g. the topic of the second channel
      const loc = error.details?.loc;
      const entries = fields.map((name) => {
        const control = state.form.locate(loc ?? [name]);
        const message = among
          ? `Must be unique among ${among}: another one has the same ${names.join(" and ")}`
          : `Must be unique: another document has the same ${names.join(" and ")}`;
        if (control) {
          markControl(control, message);
        }
        return {
          path: loc ? locText(loc) : name,
          message: among ? `already used by another of the ${among}` : "already used by another document",
          control,
        };
      });
      summaryBox(summary, "Duplicate", entries, error.message);
    } else if (error instanceof ApiError && error.status === 412 && error.details?.document) {
      // Someone else saved first: handled like a change event
      applyUpdate(error.details.document, error.details.changed_by ?? SOMEONE, error.details.changed_by ?? null, null);
    } else {
      // e.g. the reason pymongo gave for an unavailable database
      showAlert(
        typeof error.details === "string" && error.details ? `${error.message} (${error.details})` : error.message,
      );
    }
  };
  /** If-Match with the revision the edits started from (none for documents without revision). */
  const revisionHeader = () => ifMatch(state.doc?._revision);
  /** Process the events that arrived while saving. After a 412 they may be older than the version shown: reload. */
  const flushQueue = (stale) => {
    const queued = live.queue.splice(0);
    if (stale && queued.length) {
      return reload();
    }
    for (const run of queued) {
      run();
    }
    return null;
  };

  const save = async () => {
    if (blocked() || (state.raw && !setRaw(false))) {
      return null;
    }
    resetMessages();
    const { value, errors } = state.form.read();
    if (errors.length) {
      summaryBox(summary, plural(errors.length, "validation error"), applyClientErrors(errors));
      errors[0].control.focus();
      return null;
    }
    let update = null;
    if (state.doc) {
      const { changes, removed } = changedFields(live.base, value);
      if (removed.length || state.doc._invalid) {
        update = ["PUT", value];
      } else if (Object.keys(changes).length) {
        update = ["PATCH", changes];
      } else {
        setStatus(NO_CHANGES);
        return null;
      }
    }
    live.saving = true;
    refresh();
    let saved = null;
    let stale = false;
    try {
      saved = update
        ? await sendJSON(docUrl, update[0], update[1], { fetchFn, doc, headers: revisionHeader() })
        : await sendJSON(root.dataset.collectionUrl, "POST", value, { fetchFn, doc });
    } catch (error) {
      live.saving = false;
      stale = error instanceof ApiError && error.status === 412;
      handleSaveError(error);
    }
    live.saving = false;
    refresh();
    if (!saved) {
      flushQueue(stale);
      return null;
    }
    if (!state.doc) {
      // Replaces the form in the history: "back" leads to the list, not to the form that would create it again
      live.leaving = true;
      location.replace(`${listUrl}${saved.id}/`);
      return saved;
    }
    const lost = state.dataDb.available && !dataDbOf(saved).available;
    state.doc = saved;
    state.dataDb = dataDbOf(saved);
    renderForm(saved);
    showDbAlert();
    live.base = state.form.read().value;
    banner.hidden = true;
    showTitle();
    const database = state.dataDb.message ? "database" : "sensor data database";
    setStatus(
      lost ? `Saved without the database settings: the ${database} is unavailable` : "Saved",
      lost ? "warning" : null,
    );
    flushQueue(false);
    return saved;
  };

  // The sensors that stop if a host is deleted, from the current graph and the devices the hosts find now; none if the
  // graph cannot be loaded, and only those of the graph if the devices cannot be loaded
  const deleteEffects = async () => {
    if (slug !== "hosts" || !root.dataset.graphUrl) {
      return undefined;
    }
    const devices = async () => {
      try {
        return (await getJSON(root.dataset.devicesUrl, { fetchFn })).devices ?? [];
      } catch {
        return [];
      }
    };
    try {
      const [graph, found] = await Promise.all([getJSON(root.dataset.graphUrl, { fetchFn }), devices()]);
      return hostDeleteEffects(graph, docId, found);
    } catch {
      return undefined;
    }
  };

  /** Delete the sensors checked in the dialog, "<collection>/<id>"; false if one could not be deleted. */
  const removeSensors = async (values) => {
    for (const value of values) {
      const [collectionSlug, id] = value.split("/");
      try {
        const url = `${collectionUrl(root.dataset.collectionUrl, slug, collectionSlug)}${id}/`;
        await sendJSON(url, "DELETE", undefined, { fetchFn, doc });
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          continue; // Deleted meanwhile
        }
        if (!failed(error)) {
          showAlert(`The host was not deleted: ${error.message}`);
        }
        return false;
      }
    }
    return true;
  };

  // Which of the sensors `ids` have stored data ({<uuid>: bool}); null if there are none or this is not known, e.g. the
  // sensor data database is unavailable
  const storedData = async (ids) => {
    if (!ids.length) {
      return null;
    }
    try {
      // POST: a host may have more sensors than fit into a URL
      return (await sendJSON(root.dataset.storedDataUrl, "POST", { ids }, { fetchFn, doc })).stored;
    } catch {
      return null;
    }
  };

  // A sensor: unless it has no stored data, the dialog warns about the data and offers to disable the sensor instead
  // while it is enabled
  const isSensor = hasDataDbField(collection.form);
  /**
   * Disable the sensor instead of deleting it: save only "Enabled" as off. The other edits of the form stay unsaved
   * edits; those of the raw JSON move into the form and back, with the sensor disabled.
   */
  const disable = async () => {
    const raw = state.raw;
    if (raw && !setRaw(false)) {
      return false;
    }
    resetMessages();
    live.saving = true;
    refresh();
    let saved = null;
    let stale = false;
    try {
      saved = await sendJSON(docUrl, "PATCH", { enabled: false }, { fetchFn, doc, headers: revisionHeader() });
    } catch (error) {
      stale = error instanceof ApiError && error.status === 412;
      handleSaveError(error);
    }
    live.saving = false;
    if (saved) {
      // Only "Enabled" changed: the version the other edits started from is the same, with the sensor disabled and
      // the new revision
      state.doc = keepDataDb(saved, state.doc);
      live.base = { ...live.base, enabled: false };
      detachConflict("enabled");
      state.form.replace("enabled", false);
      panelSlot.replaceChildren(documentPanel(collection, state.doc));
      banner.hidden ||= live.conflicts.size === 0;
      if (raw) {
        setRaw(true);
      }
    }
    refresh();
    if (saved) {
      setStatus("Sensor disabled");
    }
    flushQueue(stale);
    return false;
  };

  const remove = async () => {
    const sensor = isSensor ? { id: docId, enabled: state.doc.enabled !== false } : null;
    const effects = await deleteEffects();
    const ids = sensor
      ? [docId]
      : [...(effects?.generic ?? []), ...(effects?.discovered ?? [])].map((stopped) => stopped.ref.id);
    const sensors = await confirmDelete(deleteDialog(title(), effects, sensor, await storedData(ids)));
    if (sensors === ALTERNATIVE) {
      return disable();
    }
    if (sensors === null) {
      return false;
    }
    resetMessages();
    // The sensors first: if one cannot be deleted, the host is kept and the page shows why
    if (!(await removeSensors(sensors))) {
      return false;
    }
    // Hold back events like while saving: the own deletion arrives before the page has left and must not show as
    // "deleted by someone"
    live.saving = true;
    refresh();
    try {
      await sendJSON(docUrl, "DELETE", undefined, { fetchFn, doc, headers: revisionHeader() });
    } catch (error) {
      live.saving = false;
      refresh();
      const stale = error instanceof ApiError && error.status === 412;
      if (stale && error.details?.document) {
        handleSaveError(error); // show what changed; the user may delete again
      } else if (!failed(error)) {
        showAlert(error.message);
      }
      flushQueue(stale);
      return false;
    }
    // Replaces the page of the deleted document in the history: "back" must not lead to a document that is gone
    live.leaving = true;
    location.replace(listUrl);
    return true;
  };

  /**
   * Whether leaving the page would lose edits: the form differs from the version the edits started from, or the raw
   * JSON was edited. Not after the own save or deletion, which leave the page.
   */
  const hasChanges = () => {
    if (!canEdit || live.leaving) {
      return false;
    }
    const { changes, removed } = changedFields(live.base, state.form.read().value);
    if (removed.length || Object.keys(changes).length) {
      return true;
    }
    return Boolean(state.raw) && rawInput.value !== JSON.stringify(withoutDataDb(live.base), null, 2);
  };

  const saveButton = h(
    "button",
    { type: "button", class: "button button--primary config-save", on: { click: save } },
    "Save",
  );
  const deleteButton = state.doc
    ? h("button", { type: "button", class: "button button--danger config-delete", on: { click: remove } }, "Delete")
    : null;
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
    h(
      "div",
      { class: "config-json__head" },
      h("h2", {}, "JSON"),
      h("div", { class: "config-json__tools" }, copyButton, canEdit ? rawToggle : null),
    ),
    preview,
    rawInput,
    rawError,
  );

  renderForm(state.doc ?? (Object.keys(prefill).length ? prefill : null));
  live.base = state.form.read().value;
  clear(root).append(
    h("div", { class: "page-head config-head" }, h("div", { class: "config-head__title" }, heading, liveNote), actions),
    deletedAlert,
    configDbAlert,
    dbAlert,
    banner,
    alert,
    h(
      "div",
      { class: "split" },
      h("div", { class: "split__main" }, formSlot),
      h("aside", { class: "split__side", aria: { label: "Document details" } }, panelSlot, summary, jsonPanel),
    ),
  );
  showTitle();
  if (state.doc?._invalid) {
    const entries = applyErrors(state.form, state.doc._invalid);
    summaryBox(
      summary,
      plural(entries.length, "validation error"),
      entries,
      "The stored document does not match the current schema. The daemon skips it until it is fixed.",
    );
  }
  if (socket && canEdit) {
    socket.subscribe("configdb", onConfigDb);
  }
  if (socket && hasDataDbField(collection.form)) {
    socket.subscribe("datadb", onDataDb);
  }
  // The names of the Kraken nodes and new nodes are updated live, keeping the chosen node
  // The devices without a config to choose the device of a new config from are updated live, keeping the chosen one
  if (socket && !state.doc && collection.id_from_device) {
    socket.subscribe("devices", (data) => {
      devices = deviceChoices(collection, data);
      state.form.setDevices(devices);
    });
  }
  // The device types that name the channels are updated live, keeping the keys
  if (socket && collection.device_types) {
    socket.subscribe("devices", (data) => {
      liveDevices = data.devices ?? [];
      state.form.setChannels(channelsOf(state.form.read().value));
    });
  }
  if (socket && hasHint(collection.form, "kraken-node-id")) {
    socket.subscribe("devices", (data) => {
      setKnownNodes(data.nodes);
      state.form.setNodeIds(nodeChoices(graphNodeIds));
    });
  }
  if (state.doc) {
    live.stream = openConfigStream(socket, { onStatus, onChange, onReset: reload });
    // After the back button the browser may show the document as it was left: load it again and merge the changes
    onPageRestore(reload, win);
  }
  Object.assign(state, {
    dbAlert,
    configDbAlert,
    save,
    remove,
    setRaw,
    copy,
    summary,
    alert,
    preview,
    rawInput,
    rawError,
    rawToggle,
    copyButton,
    heading,
    status,
    saveButton,
    live,
    banner,
    deletedAlert,
    liveNote,
    discard,
    reload,
    onChange,
    hasChanges,
    unloadHandler: guardUnload(win, hasChanges),
  });
  return state;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("config-edit");
  return root ? mount(root) : null;
}

autoMount();
