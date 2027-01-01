/**
 * Saving, disabling and deleting the document of the editor (pages/config_edit.js), with the errors of the server.
 *
 * Saving works like on the settings page (pages/admin_settings.js): only the top level fields that differ from the
 * version the edits started from are sent, as a `PATCH`, and nothing is sent if nothing changed. The whole document is
 * sent (`PUT`) only if a field was removed, which a `PATCH` cannot do, or if the stored document is invalid: the form
 * shows it repaired. A new document is created with all its fields (`POST`).
 *
 * The requests send `If-Match` with the revision the editor started from (`editor.doc._revision`). A 412 is handled
 * like a change event (config/live_changes.js). The events that arrive during a request wait until it is done.
 */

import { ApiError, ifMatch, sendJSON } from "../lib/api.js";
import { ALTERNATIVE } from "../lib/confirm_dialog.js";
import { isStale } from "../lib/conflicts.js";
import { NO_CHANGES, changedFields } from "../lib/merge.js";
import { deleteDialog } from "./delete_question.js";
import { deleteEffects, removeSensors, storedData } from "./delete_requests.js";
import { applyClientErrors, applyDuplicate, applyErrors } from "./errors.js";
import { hasDataDbField, keepDataDb } from "./data_db.js";
import { SOMEONE } from "./live_changes.js";

export class EditorRequests {
  /** `editor` is the ConfigEditor of the page: its document, form and messages are updated. */
  constructor(editor) {
    this.editor = editor;
    this.changes = editor.changes;
  }

  /** Send a change of the document, based on the revision the edits started from (none without a revision). */
  send(method, body) {
    const { doc, docUrl, deps } = this.editor;
    // The rows of the database sections have a revision of their own
    const rows = doc._data_db?.revision;
    const data = body && rows ? { ...body, _data_db: { revision: rows } } : body;
    return sendJSON(docUrl, method, data, { fetchFn: deps.fetchFn, doc: deps.doc, headers: ifMatch(doc._revision) });
  }

  setSaving(saving) {
    this.changes.saving = saving;
    this.editor.refresh();
  }

  onError(error) {
    const { editor } = this;
    if (editor.unauthorized(error)) {
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      editor.showErrors(applyErrors(editor.form, error.details));
    } else if (error instanceof ApiError && error.status === 409) {
      editor.showSummary("Duplicate", applyDuplicate(editor.form, error.details), error.message);
    } else if (isStale(error) && error.details?.document) {
      // Someone else saved first: handled like a change event
      const { document, changed_by: user } = error.details;
      this.changes.apply(document, user ?? SOMEONE, user ?? null, null);
    } else {
      // e.g. the reason pymongo gave for an unavailable database
      editor.showAlert(
        typeof error.details === "string" && error.details ? `${error.message} (${error.details})` : error.message,
      );
    }
  }

  /** The request that saves the form value of a stored document: [method, body], or null if nothing changed. */
  updateOf(value) {
    const { base, doc } = this.editor;
    const { changes, removed } = changedFields(base, value);
    if (removed.length || doc._invalid) {
      return ["PUT", value];
    }
    return Object.keys(changes).length ? ["PATCH", changes] : null;
  }

  /** Save the document. Returns the saved document or null. */
  async save() {
    const { editor, changes } = this;
    if (changes.blocked || (editor.json.raw && !editor.setRaw(false))) {
      return null;
    }
    editor.resetMessages();
    const { value, errors } = editor.form.read();
    if (errors.length) {
      editor.showErrors(applyClientErrors(errors));
      errors[0].control.focus();
      return null;
    }
    const update = editor.doc ? this.updateOf(value) : null;
    if (editor.doc && !update) {
      editor.setStatus(NO_CHANGES);
      return null;
    }
    this.setSaving(true);
    const { fetchFn, doc, location } = editor.deps;
    let saved = null;
    let stale = false;
    try {
      saved = update
        ? await this.send(...update)
        : await sendJSON(editor.root.dataset.collectionUrl, "POST", value, { fetchFn, doc });
    } catch (error) {
      changes.saving = false;
      stale = isStale(error);
      this.onError(error);
    }
    this.setSaving(false);
    if (!saved) {
      changes.flush(stale);
      return null;
    }
    if (!editor.doc) {
      // Replaces the form in the history: "back" leads to the list, not to the form that would create it again
      editor.leaving = true;
      location.replace(`${editor.listUrl}${saved.id}/`);
      return saved;
    }
    editor.showSaved(saved);
    changes.flush(false);
    return saved;
  }

  /**
   * Disable the sensor instead of deleting it: save only "Enabled" as off. The other edits of the form stay unsaved
   * edits; those of the raw JSON move into the form and back, with the sensor disabled.
   */
  async disable() {
    const { editor, changes } = this;
    const { raw } = editor.json;
    if (raw && !editor.setRaw(false)) {
      return false;
    }
    editor.resetMessages();
    this.setSaving(true);
    let saved = null;
    let stale = false;
    try {
      saved = await this.send("PATCH", { enabled: false });
    } catch (error) {
      changes.saving = false;
      stale = isStale(error);
      this.onError(error);
    }
    changes.saving = false;
    if (saved) {
      // Only "Enabled" changed: the version the other edits started from is the same, with the sensor disabled and
      // the new revision. The form still shows the database sections it was loaded with
      editor.doc = keepDataDb({ ...saved, _data_db: undefined }, editor.doc);
      editor.base = { ...editor.base, enabled: false };
      changes.fields.drop("enabled");
      editor.form.replace("enabled", false);
      editor.showDocument();
      changes.banner.hidden ||= changes.conflicts.size === 0;
      if (raw) {
        editor.setRaw(true);
      }
    }
    editor.refresh();
    if (saved) {
      editor.setStatus("Sensor disabled");
    }
    changes.flush(stale);
    return false;
  }

  /** Ask what to delete, see deleteDialog(). Returns the sensors to delete as well, ALTERNATIVE or null (cancelled). */
  async confirm() {
    const { editor } = this;
    const { root, docId, collection, deps } = editor;
    // A sensor: unless it has no stored data, the dialog warns about the data and offers to disable the sensor instead
    // while it is enabled
    const sensor = hasDataDbField(collection.form) ? { id: docId, enabled: editor.doc.enabled !== false } : null;
    const effects = await deleteEffects(root, deps);
    const ids = sensor
      ? [docId]
      : [...(effects?.generic ?? []), ...(effects?.discovered ?? [])].map((stopped) => stopped.ref.id);
    return deps.confirmDelete(deleteDialog(editor.title, effects, sensor, await storedData(root, ids, deps)));
  }

  /** Delete the document after a question. Returns whether it was deleted. */
  async remove() {
    const { editor, changes } = this;
    const sensors = await this.confirm();
    if (sensors === ALTERNATIVE) {
      return this.disable();
    }
    if (sensors === null) {
      return false;
    }
    editor.resetMessages();
    // The sensors first: if one cannot be deleted, the host is kept and the page shows why
    try {
      await removeSensors(editor.root, sensors, editor.deps);
    } catch (error) {
      if (!editor.unauthorized(error)) {
        editor.showAlert(`The host was not deleted: ${error.message}`);
      }
      return false;
    }
    // Hold back events like while saving: the own deletion arrives before the page has left and must not show as
    // "deleted by someone"
    this.setSaving(true);
    try {
      await this.send("DELETE");
    } catch (error) {
      this.setSaving(false);
      const stale = isStale(error);
      if (stale && error.details?.document) {
        this.onError(error); // show what changed; the user may delete again
      } else if (!editor.unauthorized(error)) {
        editor.showAlert(error.message);
      }
      changes.flush(stale);
      return false;
    }
    // Replaces the page of the deleted document in the history: "back" must not lead to a document that is gone
    editor.leaving = true;
    editor.deps.location.replace(editor.listUrl);
    return true;
  }
}
