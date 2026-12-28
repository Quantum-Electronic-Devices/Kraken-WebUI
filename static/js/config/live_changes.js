/**
 * The changes someone else makes to the document while it is edited (pages/config_edit.js). They arrive by the change
 * stream (config/stream.js), a refused save (412) or by loading the document again, and are merged into the form: the
 * fields the user did not touch are updated in place, fields both changed are shown as conflicts, and a banner explains
 * what happened.
 */

import { ApiError, getJSON } from "../lib/api.js";
import { clockTime, fieldConflicts, markUpdated, mergeBanner } from "../lib/conflicts.js";
import { h, setAlert } from "../lib/dom.js";
import { sentenceSubject } from "../lib/format.js";
import { sameValue, threeWay } from "../lib/merge.js";
import { hiddenAlert } from "./editor_panels.js";
import { hasDataDbField, keepDataDb, sameVersion, withDataDb } from "./data_db.js";

/** The name of whoever changed the document if the server does not know it (written outside the web UI). */
export const OUTSIDE = "someone outside the web UI";
/** The name of whoever changed the document if it is unknown (412 or reload without user). */
export const SOMEONE = "someone";
/** The name the server sends for a user of the web UI who changed the document and was deleted since. */
export const DELETED_USER = "a deleted user";

const subject = (name) => sentenceSubject(name, [OUTSIDE, SOMEONE, DELETED_USER]);

export class LiveChanges {
  /** `editor` is the ConfigEditor of the page: its document, form and status are updated. */
  constructor(editor) {
    this.editor = editor;
    /** The open conflicts: field name -> {title, value, box}. */
    this.conflicts = new Map();
    /** A change that arrived while the raw JSON could not be parsed. */
    this.pending = null;
    this.deleted = false;
    /** Whether a request of the editor is running: the changes that arrive meanwhile wait in the queue. */
    this.saving = false;
    this.queue = [];
    this.note = h("p", { class: "config-live-note", hidden: true });
    this.mergeNote = mergeBanner("config", {
      onReview: () => [...this.conflicts.keys()].map((key) => editor.form.control(key))[0].focus(),
      onDiscard: () => editor.discard(),
    });
    this.banner = this.mergeNote.el;
    this.deletedAlert = hiddenAlert("error", "config-deleted");
    this.fields = fieldConflicts("config", this.conflicts, {
      banner: this.banner,
      fieldOf: (key) => editor.form.control(key)?.el,
      onChange: () => editor.refresh(),
    });
  }

  /**
   * Saving is blocked while conflicts are unresolved, the document was deleted, a change waits for the raw JSON or a
   * request is running.
   */
  get blocked() {
    return this.conflicts.size > 0 || this.deleted || this.pending !== null || this.saving;
  }

  // ---- Conflicts ----

  /** Show the conflict box of a field below its control. */
  showConflict(key, value, title) {
    this.fields.show(key, { title, value, useTheirs: () => this.editor.form.replace(key, value) });
  }

  /** Show the conflict boxes again below the controls of a new form. */
  showConflicts() {
    for (const [key, { title, value }] of [...this.conflicts]) {
      this.showConflict(key, value, title);
    }
  }

  setConflict(key, value, name) {
    if (!this.editor.form.control(key)) {
      // A key the form does not show (only editable as raw JSON): take theirs
      this.editor.form.replace(key, value);
      return;
    }
    this.showConflict(key, value, `${name} set`);
  }

  showBanner(name, at, counts) {
    const title = `${subject(name)} changed this ${this.editor.thing} at ${at} while you were editing.`;
    this.mergeNote.show(title, name, counts);
  }

  // ---- Changes ----

  /** The time of a change (ISO, or null for now) as text. */
  clock(time) {
    return clockTime(time, new Date(this.editor.deps.now()));
  }

  /**
   * Merge a newer version of the document (from the stream, a 412 or a reload) into the editor. `name` is who changed
   * it, `user` the user name if known, `time` the ISO time of the change (or null for now).
   */
  apply(newer, name, user, time) {
    const { editor } = this;
    // The change stream does not contain the database sections, see onRows()
    const theirsDoc = keepDataDb(newer, editor.doc);
    const at = this.clock(time);
    if (editor.json.raw && !editor.setRaw(false)) {
      this.pending = { doc: theirsDoc, name, user, time };
      this.showBanner(name, at, { raw: true });
      editor.refresh();
      return;
    }
    const theirs = editor.normalize(theirsDoc);
    const { value } = editor.form.read();
    const mine = withDataDb(value, editor.doc, theirsDoc);
    const theirsFull = withDataDb(theirs, theirsDoc);
    const merge = threeWay(withDataDb(editor.base, editor.doc, theirsDoc), theirsFull, mine);
    for (const key of merge.take) {
      this.fields.drop(key);
      const control = editor.form.replace(key, theirsDoc[key]);
      if (control) {
        // The tag goes at the end of the label (or legend)
        markUpdated("config", control.el, control.el.querySelector(":scope > label, :scope > legend").lastChild, user);
      }
    }
    // Both changed it alike, or the user typed in the other version of a conflict
    for (const key of [...merge.same, ...this.conflicts.keys()].filter((name) =>
      sameValue(mine[name], theirsFull[name]),
    )) {
      this.fields.drop(key);
    }
    for (const key of merge.conflicts) {
      this.setConflict(key, theirsDoc[key], user ?? name);
    }
    editor.doc = theirsDoc;
    editor.base = theirs;
    editor.showTitle();
    editor.showDocument();
    if (!merge.dirty && !this.conflicts.size) {
      this.banner.hidden = true;
      editor.setStatus(`Updated by ${user ?? name} at ${at}`, "muted");
    } else {
      this.showBanner(name, at, { conflicts: this.conflicts.size, taken: merge.take.length });
    }
    editor.refresh();
  }

  /** Merge the change that waited for the raw JSON, if there is one. */
  applyPending() {
    if (this.pending) {
      const { doc, name, user, time } = this.pending;
      this.pending = null;
      this.apply(doc, name, user, time);
    }
  }

  /** Drop the conflicts and the change that waits for the raw JSON; the document is then the newest version. */
  discard() {
    if (this.pending) {
      this.editor.doc = this.pending.doc;
      this.pending = null;
    }
    this.conflicts.clear();
  }

  markDeleted(name, time) {
    const { editor } = this;
    this.deleted = true;
    this.banner.hidden = true;
    editor.setStatus(""); // e.g. an earlier "Saved": the document is gone
    setAlert(
      this.deletedAlert,
      `${subject(name)} deleted this ${editor.thing} at ${this.clock(time)}. ` +
        "It can no longer be saved; copy your changes from the JSON panel if you need them.",
    );
    editor.refresh();
  }

  /** Load the document again after changes may have been missed, and merge it if it changed. */
  async reload() {
    const { editor } = this;
    if (this.saving) {
      this.queue.push(() => this.reload());
      return;
    }
    const shown = editor.doc;
    let fresh;
    let failure = null;
    try {
      fresh = await getJSON(editor.docUrl, { fetchFn: editor.deps.fetchFn });
    } catch (error) {
      failure = error;
    }
    if (this.saving || editor.doc !== shown) {
      // A save or a change went past the request: its answer may be older than the document shown
      await this.reload();
      return;
    }
    if (failure) {
      if (failure instanceof ApiError && failure.status === 404 && !this.deleted) {
        this.markDeleted(SOMEONE, null);
      }
      return;
    }
    if (!this.deleted && !sameVersion(fresh, editor.doc)) {
      // Whoever changed the rows of the database sections is known, but not who changed the document
      const rows = fresh._data_db;
      const writer = rows?.revision !== editor.doc._data_db?.revision ? (rows?.changed_by ?? null) : null;
      this.apply(fresh, writer ?? SOMEONE, writer, null);
    }
  }

  /** A change of the stream, of any document. */
  onChange(change) {
    const { doc, slug } = this.editor;
    if (change.slug !== slug || change.id !== doc.id || this.deleted) {
      return;
    }
    if (this.saving) {
      this.queue.push(() => this.onChange(change));
      return;
    }
    if (change.op === "delete") {
      this.markDeleted(change.user ?? OUTSIDE, change.time);
    } else if (change.document && (change.revision ?? change.document._revision) !== doc._revision) {
      this.apply(change.document, change.user ?? OUTSIDE, change.user, change.time);
    }
  }

  /**
   * The database sections of the sensor `id` changed, or those of any sensor without an id: load them again. They are
   * not stored in the configuration database, so the change of a document comes without them.
   */
  async onRows(id) {
    const { doc, collection } = this.editor;
    if (!this.deleted && (!id || id === doc.id) && hasDataDbField(collection.form)) {
      await this.reload();
    }
  }

  /** The state of the stream: a note tells that there are no live updates. */
  onStatus({ live, reason }) {
    this.note.hidden = Boolean(live);
    this.note.textContent = live ? "" : `Live updates unavailable${reason ? `: ${reason}` : ""}`;
  }

  /** Process the events that arrived while saving. After a 412 they may be older than the version shown: reload. */
  flush(stale) {
    const queued = this.queue.splice(0);
    if (stale && queued.length) {
      return this.reload();
    }
    for (const run of queued) {
      run();
    }
    return null;
  }
}
