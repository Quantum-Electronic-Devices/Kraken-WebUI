/**
 * The service settings page (templates/web/admin_settings.html), admins only.
 *
 * The sections are generated from the fields of `GET settings/`, grouped by their `group`. Changes are staged in the
 * form and sent with "Save changes" as one `PATCH` of the changed fields only; the response (the new `GET` body)
 * replaces the form. "Test connection" tests the unsaved values of its section without storing them, and "Send test
 * email" sends an email to the admin's own address with the unsaved values of the SMTP server.
 *
 * The "Live" line under the title (lib/live_line.js) shows when and by whom the settings were last changed. It follows
 * the stream "settings" of the WebSocket: when another admin saves, the newer settings are merged into the form like
 * in the configuration editor (config/merge.js). Fields the user did not touch take the new value, fields only the user
 * changed keep theirs, and fields both changed to different values are conflicts: the user picks "Use theirs" or
 * "Keep mine" for each before saving. Passwords are not sent to the page, so a changed password cannot be compared:
 * an applied one is kept.
 *
 * A save is based on the `revision` of the settings in the form (`If-Match`). If another admin saved first, e.g. at
 * the same moment, the server refuses it with 412 and the current settings: they are merged the same way, and the
 * changes are saved again unless there are conflicts to resolve first.
 *
 * While a save is sent, the stream is not followed: the response replaces the form. A change seen in that time is
 * followed once the save ended, whether it succeeded or failed (e.g. 422, checked before the revision), if it is newer
 * than the settings in the form then. A loaded version older than the one in the form (e.g. a reload that ends after a
 * newer save) is ignored.
 *
 * A password is only sent to the server it was stored for. If a setting of that server changes (e.g. the host of a
 * database), "Save changes", "Test connection" and "Send test email" first ask for the password in a dialog
 * (lib/password_dialog.js, see admin/fields.js `passwordsToEnter`) and send it in `confirm_passwords` ({password
 * field: password}): the server compares it with the stored password or the one set in the environment and keeps that
 * one for the new server. A new password typed into the password field is sent as its value and stored, without the
 * dialog. The field of the dialog names the server (PASSWORD_LABELS), e.g. "SMTP server password", and several
 * passwords are asked for one after another. An error of an entered password (e.g. a wrong one) is shown in the
 * dialog, which stays open; other errors close it and are shown on the page. The passwords are kept for the automatic
 * save again after a 412, never after the dialog closed.
 */

import { ApiError, getJSON, handleAuthError, sendJSON } from "../lib/api.js";
import { clear, errorAlert, h } from "../lib/dom.js";
import { sentenceSubject } from "../lib/format.js";
import { findLiveLine, followConnection, lastChange, newerChange, readLast, showLive } from "../lib/live_line.js";
import { guardUnload } from "../lib/page.js";
import { passwordDialog } from "../lib/password_dialog.js";
import { sharedSocket } from "../lib/socket.js";
import { adminTabs, setAlert } from "../admin/common.js";
import { changedValues, displayText, passwordsToEnter, sectionsOf, sourceLegend } from "../admin/fields.js";
import { NO_CHANGES, threeWay } from "../config/merge.js";
import { conflictBox, mergeBanner, resolveText, statusSetter } from "../config/merge_ui.js";
import { clockTime } from "../config/stream.js";
import { buildSection, startupPanel } from "../admin/sections.js";

/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT = "Changes saved by other admins are shown here as soon as they are saved.";

/** Who changed the settings, for the banner and the conflicts. */
export const SOMEONE = "another admin";

/** The label of the field of the password dialog, by password: it names the server the password is for. */
export const PASSWORD_LABELS = Object.freeze({
  config_db_password: "Kraken config DB password",
  data_db_password: "Sensor data DB password",
  mqtt_password: "MQTT broker password",
  email_password: "SMTP server password",
});

/** The values that can be merged, as the texts of their inputs: {name: text}. Passwords and locked fields cannot. */
export function mergeableValues(fields) {
  return Object.fromEntries(
    fields.filter((field) => !field.is_secret && !field.locked).map((field) => [field.name, displayText(field.value)]),
  );
}

/** Whether the time `at` (ISO 8601) is later than `than`; a missing `than` is earlier than any time. */
export function isNewer(at, than) {
  return Boolean(at) && (!than || new Date(at) > new Date(than));
}

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    document: doc = globalThis.document,
    window: win = globalThis.window,
    socket = sharedSocket(root.ownerDocument),
  } = {},
) {
  const { settingsUrl, testUrl, testEmailUrl } = root.dataset;
  // The "Live" line under the title, rendered by the server with the current state (components/live_line.html)
  const liveEl = findLiveLine(root.ownerDocument);
  if (!liveEl.isConnected) {
    root.ownerDocument.querySelector(".page-head h1")?.after(liveEl);
  }
  const live = { status: { live: true }, last: readLast(liveEl) };
  const updateLive = () => showLive(liveEl, live.status, live.last, LIVE_HINT);
  clear(root).append(h("p", { class: "muted" }, "Loading …"));
  let body;
  try {
    body = await getJSON(settingsUrl, { fetchFn });
  } catch (error) {
    if (!handleAuthError(error, location)) {
      clear(root).append(errorAlert(error.message));
    }
    return null;
  }

  const tabs = adminTabs({
    active: "settings",
    settingsUrl: root.dataset.settingsPageUrl,
    usersUrl: root.dataset.usersPageUrl,
    userCount: root.dataset.userCount,
  });
  const status = h("span", { class: "admin-status", role: "status" });
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, saveButton);
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const mergeNote = mergeBanner("admin", {
    onReview: () => controlOf(state.conflicts.keys().next().value).control.focus(),
    onDiscard: () => render(state.body),
  });
  const banner = mergeNote.el;
  const grid = h("div", { class: "admin-grid" });
  const startupSlot = h("div", {});
  // conflicts: field name -> {value: the text of theirs, name: who set it, box}
  // passwordErrors: {name, messages} of a password entered in the dialog that the server refused
  // missed: the last change of the stream seen while saving, followed once the save ended
  const state = {
    body,
    sections: [],
    tabs,
    alert,
    banner,
    status,
    saveButton,
    conflicts: new Map(),
    saving: false,
    missed: null,
    passwordErrors: null,
  };

  const allControls = () => state.sections.flatMap((section) => section.controls);
  /** The text next to the save button; `kind` "warning" instead of the green of "Saved". */
  const setStatus = statusSetter(status, "admin-status");
  const controlOf = (name) => allControls().find((control) => control.name === name);
  const render = (data) => {
    state.body = data;
    state.conflicts.clear();
    banner.hidden = true;
    live.last = newerChange(live.last, lastChange(data));
    updateLive();
    state.sections = sectionsOf(data.fields).map((section) =>
      buildSection(section, { onTest: test, onTestEmail: (item) => test(item, "email") }),
    );
    grid.replaceChildren(...state.sections.map((section) => section.el));
    startupSlot.replaceChildren(startupPanel(data.environment_only));
    refresh();
  };
  /** Save is disabled while conflicts are unresolved. */
  const refresh = () => {
    const count = state.conflicts.size;
    saveButton.disabled = state.saving || count > 0;
    if (count) {
      setStatus(resolveText(count), "warning");
    } else if (status.classList.contains("admin-status--warning")) {
      setStatus("");
    }
    mergeNote.setConflicts(count);
  };
  const resolve = (name) => {
    state.conflicts.get(name)?.box.remove();
    controlOf(name)?.el.classList.remove("admin-conflict");
    state.conflicts.delete(name);
    // The banner was about the conflicts: it goes with the last one
    banner.hidden ||= state.conflicts.size === 0;
    refresh();
  };
  /** Show the value of the other version below the control of a field both changed. */
  const showConflict = (name, value, who) => {
    const control = controlOf(name);
    const box = conflictBox("admin", {
      title: `${who} set`,
      value,
      empty: "none (the default)",
      onUseTheirs: () => (control.reset(), resolve(name)),
      onKeepMine: () => resolve(name),
    });
    control.el.classList.add("admin-conflict");
    control.el.append(box);
    state.conflicts.set(name, { value, name: who, box });
  };

  /**
   * Merge newer settings saved by another admin (`change`: {updated_at, updated_by}) into the form: the form is built
   * from them, and the edits are put back where they are kept or conflict.
   */
  const merge = (theirs, change) => {
    const who = change.updated_by ?? SOMEONE;
    const base = mergeableValues(state.body.fields);
    const theirsValues = mergeableValues(theirs.fields);
    const edited = allControls().filter((control) => control.changed());
    const mine = {
      ...base,
      ...Object.fromEntries(
        edited.filter((control) => control.name in base).map((control) => [control.name, control.snapshot()]),
      ),
    };
    const result = threeWay(base, theirsValues, mine);
    // Unresolved conflicts whose value was not changed again stay conflicts
    const open = [...state.conflicts.entries()].filter(
      ([name]) => result.keep.includes(name) && mine[name] !== theirsValues[name],
    );
    const snapshots = new Map(edited.map((control) => [control.name, control.snapshot()]));
    render(theirs);
    for (const [name, snapshot] of snapshots) {
      // Kept, conflicting and secret edits; fields both changed alike are now unchanged
      if (!result.same.includes(name)) {
        controlOf(name)?.restore(snapshot);
      }
    }
    for (const name of result.take) {
      controlOf(name)?.markUpdated(change.updated_by);
    }
    for (const name of result.conflicts) {
      showConflict(name, theirsValues[name], who);
    }
    for (const [name, conflict] of open) {
      showConflict(name, conflict.value, conflict.name);
    }
    if (!result.dirty) {
      // Who changed what and when is in the live line; an earlier "Saved" no longer applies
      setStatus("");
    } else {
      const at = clockTime(change.updated_at);
      mergeNote.show(`${sentenceSubject(who, [SOMEONE])} changed the settings at ${at} while you were editing.`, who, {
        conflicts: state.conflicts.size,
        taken: result.take.length,
      });
    }
    refresh();
  };
  const resetMessages = () => {
    setAlert(alert, null);
    setStatus("");
    for (const control of allControls()) {
      control.showErrors([]);
    }
  };
  /** Show the errors of a 422 response under the fields. Errors of unknown fields go to the alert. */
  const showFieldErrors = (error) => {
    const unknown = [];
    for (const [name, messages] of Object.entries(error.details ?? {})) {
      const control = allControls().find((item) => item.name === name);
      if (control) {
        control.showErrors(messages);
      } else {
        unknown.push(`${name}: ${messages.join(" ")}`);
      }
    }
    setAlert(alert, unknown.length ? `${error.message} ${unknown.join(" ")}` : error.message);
  };
  /** Keep the errors of a password entered in the dialog (in `passwords`) for the dialog. Returns true if any. */
  const keepPasswordErrors = (error, passwords) => {
    const details = error instanceof ApiError && error.status === 422 ? (error.details ?? {}) : {};
    const name = Object.keys(passwords).find((key) => details[key]);
    state.passwordErrors = name ? { name, messages: details[name] } : null;
    return Boolean(name);
  };
  /** The entered `passwords` of the `controls` that need them now: {name: password}. */
  const passwordsFor = (controls, passwords) =>
    Object.fromEntries(
      passwordsToEnter(controls)
        .filter((control) => control.name in passwords)
        .map((control) => [control.name, passwords[control.name]]),
    );
  /** The `values` with the `entered` passwords in `confirm_passwords`, if any. */
  const confirmed = (values, entered) =>
    Object.keys(entered).length ? { ...values, confirm_passwords: entered } : values;
  const handleError = (error) => {
    if (handleAuthError(error, location)) {
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      showFieldErrors(error);
    } else {
      setAlert(alert, error.message);
    }
  };

  /**
   * Save the changes. `passwords` ({name: password}) are those entered in the dialog; without them (null), the dialog
   * asks for the passwords whose server changes first, and nothing is sent yet.
   */
  async function save(passwords = null) {
    resetMessages();
    const changes = changedValues(allControls());
    if (Object.keys(changes).length === 0) {
      setStatus(NO_CHANGES);
      return null;
    }
    if (passwords === null && askPasswords(allControls(), save)) {
      return null;
    }
    state.saving = true;
    refresh();
    let saved = null;
    let stale = null;
    const entered = passwordsFor(allControls(), passwords ?? {});
    try {
      const headers = { "If-Match": `"${state.body.revision}"` };
      saved = await sendJSON(settingsUrl, "PATCH", confirmed(changes, entered), { fetchFn, doc, headers });
    } catch (error) {
      if (error instanceof ApiError && error.status === 412 && error.details?.fields) {
        stale = error.details;
      } else if (!keepPasswordErrors(error, entered)) {
        handleError(error);
      }
    }
    state.saving = false;
    refresh();
    if (stale) {
      // Another admin saved first: merge their settings, then save again (with the same passwords, not asking again)
      // unless there are conflicts to resolve
      merge(stale, stale);
      catchUp();
      return state.conflicts.size ? null : save(passwords ?? {});
    }
    if (saved) {
      render(saved);
      setStatus("Saved");
    }
    catchUp();
    return saved;
  }

  /** Follow a change of the stream seen while saving, now that the save ended. */
  function catchUp() {
    const change = state.missed;
    state.missed = null;
    if (change) {
      followChange(change);
    }
  }

  /**
   * Follow a change saved by another admin (`change`: {updated_at, updated_by} of the stream): reload the settings and
   * merge them into the form. Nothing is done for a change not newer than the settings in the form, e.g. the one saved
   * by this page.
   */
  async function followChange(change) {
    if (state.saving) {
      state.missed = change;
      return;
    }
    if (!isNewer(change.updated_at, state.body.updated_at)) {
      return;
    }
    live.last = newerChange(live.last, lastChange(change));
    updateLive();
    let theirs;
    try {
      theirs = await getJSON(settingsUrl, { fetchFn });
    } catch (error) {
      handleError(error);
      return;
    }
    if (state.saving) {
      // A save started meanwhile: its response replaces the form, the change is followed after it
      state.missed = change;
    } else if (isNewer(theirs.updated_at, state.body.updated_at)) {
      merge(theirs, theirs);
    }
  }

  /**
   * Test the connection of a section (`kind` "test"), or send a test email with its settings ("email"). Like `save`,
   * the passwords whose server changes are asked for first.
   */
  async function test(section, kind = "test", passwords = null) {
    resetMessages();
    section.setResult(null);
    if (passwords === null && askPasswords(section.controls, (entered) => test(section, kind, entered))) {
      return null;
    }
    section.setTesting(true, kind);
    const entered = passwordsFor(section.controls, passwords ?? {});
    const overrides = confirmed(changedValues(section.controls), entered);
    let result = null;
    try {
      result =
        kind === "email"
          ? await sendJSON(testEmailUrl, "POST", { overrides }, { fetchFn, doc })
          : await sendJSON(testUrl, "POST", { target: section.group, overrides }, { fetchFn, doc });
      section.setResult(result);
    } catch (error) {
      if (!keepPasswordErrors(error, entered)) {
        handleError(error);
      }
    }
    section.setTesting(false);
    return result;
  }

  /**
   * The passwords asked for in the dialog: {needed: [{name, label}], entered: {name: password}, current: the one asked
   * for now, next: the one to ask for once the dialog closed, send(entered)}. Null while the dialog is closed.
   */
  let asking = null;
  const dialog = passwordDialog({
    doc: root.ownerDocument,
    onConfirm: async (password) => {
      asking.entered[asking.current.name] = password;
      const next = asking.needed.find((item) => !(item.name in asking.entered));
      if (next) {
        asking.next = next; // The dialog closes and opens again for it
        return null;
      }
      state.passwordErrors = null;
      const result = await asking.send({ ...asking.entered });
      const wrong = state.passwordErrors;
      if (wrong) {
        // The dialog stays open for the refused password; the others are kept
        ask(asking.needed.find((item) => item.name === wrong.name));
        return { passwordErrors: wrong.messages };
      }
      return result;
    },
    onClose: () => {
      const next = asking?.next;
      if (next) {
        asking.next = null;
        ask(next);
        dialog.open();
      } else {
        asking = null; // Nothing of the passwords is kept
      }
    },
  });
  const dialogLabel = dialog.el.querySelector("label");
  /** Ask for the password `item` in the dialog, labelled with its server, see PASSWORD_LABELS. */
  const ask = (item) => {
    asking.current = item;
    dialogLabel.textContent = item.label;
  };
  /**
   * Open the dialog if passwords of the `controls` have to be entered; Confirm calls `send(entered)`. Returns whether
   * the dialog was opened.
   */
  function askPasswords(controls, send) {
    const needed = passwordsToEnter(controls).map((control) => ({
      name: control.name,
      label: PASSWORD_LABELS[control.name],
    }));
    if (!needed.length) {
      return false;
    }
    asking = { needed, entered: {}, next: null, send };
    ask(needed[0]);
    dialog.open();
    return true;
  }

  saveButton.addEventListener("click", () => save());
  render(body);
  clear(root).append(tabs.el, banner, alert, sourceLegend(), grid, startupSlot);
  const hasChanges = () => Object.keys(changedValues(allControls())).length > 0;
  Object.assign(state, { save, test, hasChanges, passwordDialog: dialog, unloadHandler: guardUnload(win, hasChanges) });
  if (socket) {
    follow(socket);
  }
  return state;

  /** Follow the changes of other admins (the stream "settings") and the connection of the WebSocket. */
  function follow(liveSocket) {
    followConnection(liveSocket, win, (status) => {
      live.status = status;
      updateLive();
    });
    liveSocket.subscribe("settings", followChange);
  }
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-settings");
  return root ? mount(root) : null;
}

autoMount();
