/**
 * The profile page (templates/web/profile.html), like the admin settings page (pages/admin_settings.js): the server
 * renders the form, and this script saves it without leaving the page and merges the changes made meanwhile into it.
 *
 * Changed inputs are marked. "Save changes" sends the form to `PATCH api/profile/` (web.views.profile_api), unless
 * nothing changed, and shows the result next to the button; the errors of the fields are shown below them. Without the
 * script, the form is posted to the page.
 *
 * The page follows the stream "profile" of the WebSocket: the name and the email address of the user, sent whenever
 * someone, e.g. an admin, saves them. The role shown under "Account" follows it too. The new values are merged three-way (config/merge.js) with the values the page was
 * loaded with (the hidden `base_<field>` inputs) and the inputs: fields the user did not touch take the new value,
 * fields only the user changed keep theirs, and fields both changed to different values are conflicts: the user picks
 * "Use theirs" or "Keep mine" for each before saving. The base inputs then hold the new values, so that the server
 * keeps the values of the form (see web.forms.ProfileForm, which merges the same way if the page was not live).
 *
 * A new email address needs the current password (web.forms.ProfileForm): its field is shown only while the address
 * differs from the saved one, ignoring the case, and is cleared when it is hidden or saved.
 *
 * The "Live" line under the title shows whether the page follows the changes.
 */

import { ApiError, sendJSON } from "../lib/api.js";
import { h, icon } from "../lib/dom.js";
import { capitalize } from "../lib/format.js";
import { followConnection, showLive } from "../lib/live_line.js";
import { sharedSocket } from "../lib/socket.js";
import { guardUnload, handleAuthError } from "../admin/common.js";
import { sameValue, threeWay } from "../config/merge.js";
import { conflictBox, mergeBanner, resolveText, statusSetter } from "../config/merge_ui.js";
import { clockTime } from "../config/stream.js";

/** The fields that are merged, the inputs of the same names. */
export const FIELDS = ["first_name", "last_name", "email"];
/** The text next to the save button once the address that a link was sent to is confirmed, e.g. in another tab. */
export const CONFIRMED_STATUS = "Your email address is confirmed";
/** The fields of the password change, changed if filled in. */
export const PASSWORDS = ["old_password", "new_password", "new_password_repeated"];
/** The input of the current password, needed for a new email address; the script asks for it in a dialog. */
export const CURRENT_PASSWORD = "current_password";
/** The title of the dialog that asks for the password. */
export const PASSWORD_TITLE = "Password required";
/** The text of the dialog, kept generic: it may ask for the password before other sensitive changes too. */
export const PASSWORD_TEXT = "Password required to change sensitive data.";
/** The error of the dialog if Confirm is pressed without a password, shown like a wrong one. */
export const PASSWORD_EMPTY = "Enter your password.";
/** The text next to the save button if nothing changed. */
export const NO_CHANGES = "No changes to save";
/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT =
  "Changes saved elsewhere, e.g. by an admin, are merged into the form as soon as they are saved.";
/** Who changed the profile, for the banner and the conflicts: the stream does not tell. */
export const SOMEONE = "someone else";

/** Follow the changes of the profile. Returns the page state (for tests) or null without the form. */
export function mount(
  form,
  {
    socket = sharedSocket(form.ownerDocument),
    window: win = globalThis.window,
    now = () => new Date(),
    fetchFn = globalThis.fetch,
    location = globalThis.location,
  } = {},
) {
  const doc = form.ownerDocument;
  const input = (name) => form.elements.namedItem(name);
  const read = (prefix = "") => Object.fromEntries(FIELDS.map((name) => [name, input(`${prefix}${name}`).value]));
  const fieldOf = (name) => input(name).closest(".admin-field");
  const saveButton = form.querySelector(".admin-save");
  const actions = saveButton.parentElement;
  let status = actions.querySelector(".admin-status");
  if (!status) {
    status = h("span", { class: "admin-status", role: "status" });
    saveButton.before(status);
  }
  const mergeNote = mergeBanner("admin", {
    onReview: () => input(state.conflicts.keys().next().value).focus(),
    onDiscard: () => discard(),
  });
  const banner = mergeNote.el;
  form.querySelector(".page-head").after(banner);
  const liveEl = doc.getElementById("live-line");
  const verificationEl = doc.getElementById("email-verification");
  const roleEl = doc.getElementById("profile-role");
  // conflicts: field name -> {value: theirs, box}; pending: the last change that arrived while saving
  const state = {
    form,
    banner,
    status,
    saveButton,
    conflicts: new Map(),
    live: { live: true },
    saving: false,
    pending: null,
    resolveShown: false,
    // The text next to the save button tells to open the link mailed to the address
    linkSent: false,
    // The errors of the current password of the last save, shown in the dialog
    passwordErrors: null,
  };

  /** The text next to the save button; `kind` "warning" instead of the green of "Saved". */
  const showStatus = statusSetter(status, "admin-status");
  const setStatus = (text, kind = null) => {
    state.linkSent = false;
    showStatus(text, kind);
  };
  /** Whether a field differs from the values saved last; a password field if it is filled in. */
  const isChanged = (name) =>
    PASSWORDS.includes(name) ? input(name).value !== "" : input(name).value !== input(`base_${name}`).value;
  const hasChanges = () => [...FIELDS, ...PASSWORDS].some(isChanged);
  /** Mark the changed inputs, like the admin page. */
  const markChanged = () => {
    for (const name of [...FIELDS, ...PASSWORDS]) {
      input(name).classList.toggle("input--changed", isChanged(name));
    }
  };
  /** A new email address needs the current password: another address than the saved one, ignoring the case. */
  const needsPassword = () => {
    const email = input("email").value.trim();
    return email !== "" && email.toLowerCase() !== input("base_email").value.trim().toLowerCase();
  };
  /** Save is disabled while saving and while conflicts are unresolved. */
  const refresh = () => {
    const count = state.conflicts.size;
    saveButton.disabled = state.saving || count > 0;
    if (count) {
      setStatus(resolveText(count), "warning");
    } else if (state.resolveShown) {
      setStatus("");
    }
    state.resolveShown = count > 0;
    mergeNote.setConflicts(count);
  };
  /** Remove the marks of an earlier merge or save from a field: the tag, the conflict and the errors. */
  const unmark = (name) => {
    const field = fieldOf(name);
    field.classList.remove("admin-updated", "admin-conflict");
    field.querySelector(".admin-updated-tag")?.remove();
    field.querySelectorAll(".field__error").forEach((error) => error.remove());
    input(name).removeAttribute("aria-invalid");
  };
  const resolve = (name) => {
    state.conflicts.get(name)?.box.remove();
    fieldOf(name).classList.remove("admin-conflict");
    state.conflicts.delete(name);
    // The banner was about the conflicts: it goes with the last one
    banner.hidden ||= state.conflicts.size === 0;
    refresh();
  };
  /** Tag the label of a field that took the new value. */
  const markUpdated = (name) => {
    const field = fieldOf(name);
    field.classList.add("admin-updated");
    field.querySelector(".admin-updated-tag") ??
      field.querySelector(".admin-field__label label").after(h("span", { class: "admin-updated-tag" }, "updated"));
  };
  /** Show the new value below the input of a field both changed. */
  const showConflict = (name, value) => {
    state.conflicts.get(name)?.box.remove();
    const box = conflictBox("admin", {
      title: `${capitalize(SOMEONE)} set`,
      value,
      empty: "empty",
      onUseTheirs: () => ((input(name).value = value), resolve(name), markChanged()),
      onKeepMine: () => resolve(name),
    });
    fieldOf(name).classList.add("admin-conflict");
    fieldOf(name).append(box);
    state.conflicts.set(name, { value, box });
  };

  /** Merge the profile saved elsewhere into the form, see the module docstring. */
  const merge = (data) => {
    const base = read("base_");
    const theirs = { ...base, ...Object.fromEntries(FIELDS.filter((name) => name in data).map((n) => [n, data[n]])) };
    if (sameValue(base, theirs)) {
      return; // e.g. the current values, sent when the page subscribes
    }
    const mine = read();
    const result = threeWay(base, theirs, mine);
    for (const name of FIELDS) {
      input(`base_${name}`).value = theirs[name];
    }
    for (const name of [...result.take, ...result.same, ...result.conflicts]) {
      unmark(name);
    }
    for (const name of result.take) {
      input(name).value = theirs[name];
      markUpdated(name);
    }
    for (const name of result.same) {
      resolve(name);
    }
    for (const name of result.conflicts) {
      showConflict(name, theirs[name]);
    }
    markChanged();
    if (!result.dirty) {
      // An earlier "Saved" no longer applies
      setStatus("");
    } else {
      mergeNote.show(`Your profile was changed at ${clockTime(now().toISOString())} while you were editing.`, SOMEONE, {
        conflicts: state.conflicts.size,
        taken: result.take.length,
      });
    }
    refresh();
  };
  /** Show the values saved last instead of the edits. Passwords are kept. */
  const discard = () => {
    for (const name of FIELDS) {
      state.conflicts.get(name)?.box.remove();
      unmark(name);
      input(name).value = input(`base_${name}`).value;
    }
    state.conflicts.clear();
    banner.hidden = true;
    markChanged();
    refresh();
  };
  /** Show whether the stored address `email` is confirmed, with a button to mail the link again if not. */
  const showVerification = (email, verified) => {
    if (!verificationEl) {
      return;
    }
    verificationEl.hidden = !email;
    verificationEl.classList.toggle("profile-verification--ok", verified);
    const text = verified ? "Confirmed" : `Not confirmed yet: open the link sent to ${email}.`;
    verificationEl.replaceChildren(
      h("span", { class: "profile-verification__state" }, text),
      ...(verified ? [] : [resendButton]),
    );
  };
  /** Mail the confirmation link again; the result is shown next to the save button. */
  const resend = async () => {
    resendButton.disabled = true;
    try {
      const result = await sendJSON(verificationEl.dataset.url, "POST", undefined, { fetchFn, doc });
      setStatus(result.message);
      state.linkSent = true;
    } catch (error) {
      if (!handleAuthError(error, location)) {
        setStatus(error.message, "warning");
      }
    }
    resendButton.disabled = false;
  };
  const resendButton = h(
    "button",
    { type: "button", class: "button button--small profile-verification__resend", on: { click: resend } },
    "Send the link again",
  );
  /**
   * A profile saved elsewhere: merge it into the form and show whether its address is confirmed. Once it is, the text
   * next to the save button no longer tells to open the link.
   */
  const update = (data) => {
    merge(data);
    if ("email_verified" in data) {
      showVerification(data.email, data.email_verified);
      if (data.email_verified && state.linkSent) {
        setStatus(CONFIRMED_STATUS);
      }
    }
    if (data.role && roleEl) {
      roleEl.className = `tag role-tag--${data.role}`;
      roleEl.textContent = data.role;
    }
  };
  /** Remove the errors of the last save. */
  const clearErrors = () => {
    form.querySelectorAll(".field__error, .profile-errors").forEach((el) => el.remove());
    form.querySelectorAll("[aria-invalid]").forEach((el) => el.removeAttribute("aria-invalid"));
  };
  /** Show the errors of a 422 below their fields; the errors of no field above the password fields. */
  const showErrors = (errors) => {
    for (const [name, messages] of Object.entries(errors)) {
      if (name === CURRENT_PASSWORD) {
        state.passwordErrors = messages; // Shown in the dialog, see confirm()
        continue;
      }
      const control = input(name);
      if (control) {
        control.setAttribute("aria-invalid", "true");
        fieldOf(name).append(...messages.map((message) => h("span", { class: "field__error" }, message)));
      } else {
        const fields = input(PASSWORDS[0]).closest(".admin-fields");
        fields.before(
          h("div", { class: "alert alert--error profile-errors", role: "alert" }, h("span", {}, messages.join(" "))),
        );
      }
    }
  };
  /** The profile was saved: the values are the current ones, the password fields are cleared. */
  const saved = (values) => {
    for (const name of FIELDS) {
      unmark(name);
      input(name).value = values[name];
      input(`base_${name}`).value = values[name];
    }
    for (const name of PASSWORDS) {
      input(name).value = "";
    }
    input(CURRENT_PASSWORD).value = "";
    banner.hidden = true;
    markChanged();
  };
  /** Not saved: show the errors, and the values the server took from a change made meanwhile. */
  const notSaved = (error) => {
    if (handleAuthError(error, location)) {
      return;
    }
    setStatus(error.message, "warning");
    if (!(error instanceof ApiError && error.status === 422 && error.details?.errors)) {
      return;
    }
    const { errors, values, merged, base } = error.details;
    for (const name of FIELDS) {
      input(`base_${name}`).value = base[name];
    }
    for (const name of merged) {
      input(name).value = values[name];
      markUpdated(name);
    }
    showErrors(errors);
    markChanged();
  };

  const passwordDialog = makePasswordDialog();

  async function save() {
    if (state.saving || state.conflicts.size) {
      return null;
    }
    clearErrors();
    if (!hasChanges()) {
      setStatus(NO_CHANGES);
      return null;
    }
    if (needsPassword() && !passwordDialog.confirming) {
      passwordDialog.open();
      return null;
    }
    state.passwordErrors = null;
    const names = [...FIELDS, ...FIELDS.map((name) => `base_${name}`), ...PASSWORDS, CURRENT_PASSWORD];
    const body = Object.fromEntries(names.map((name) => [name, input(name).value]));
    state.saving = true;
    setStatus("");
    refresh();
    let result = null;
    try {
      result = await sendJSON(form.dataset.apiUrl, "PATCH", body, { fetchFn, doc });
    } catch (error) {
      notSaved(error);
    }
    state.saving = false;
    if (result) {
      saved(result.values);
      setStatus(result.message);
      state.linkSent = !result.email_verified;
      showVerification(result.values.email, result.email_verified);
      if (result.password_changed) {
        // The session has a new key: the server closes the connection of the old one
        socket?.renew();
      }
    }
    refresh();
    // A change saved elsewhere while saving; ignored if the response already had it
    const pending = state.pending;
    state.pending = null;
    if (pending) {
      update(pending);
    }
    return result;
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    save();
  });
  form.addEventListener("input", markChanged);
  markChanged();
  refresh();
  if (verificationEl) {
    // Wire the button of the state rendered by the server
    showVerification(input("base_email").value, verificationEl.dataset.verified === "true");
  }
  Object.assign(state, {
    merge,
    update,
    discard,
    save,
    resend,
    hasChanges,
    passwordDialog,
    unloadHandler: guardUnload(win, hasChanges),
  });
  // The script asks for the current password in a dialog; the field below the address is for pages without it
  fieldOf(CURRENT_PASSWORD).hidden = true;
  if (socket) {
    follow(socket);
  }
  return state;

  /**
   * The dialog that asks for the current password before a new email address is saved, centered over the page. Confirm
   * saves the form with the password; an error of the password is shown in the dialog, which stays open, other errors
   * close it and are shown on the page. Cancel and Esc close it without saving; the edits stay.
   */
  function makePasswordDialog() {
    const passwordInput = h("input", {
      class: "input",
      id: "password-dialog-input",
      type: "password",
      autocomplete: "current-password",
    });
    const error = h("span", { class: "field__error", role: "alert" });
    error.hidden = true;
    const confirmButton = h(
      "button",
      { type: "submit", class: "button button--primary" },
      h("span", { class: "spinner", aria: { hidden: "true" } }),
      "Confirm",
    );
    const cancelButton = h("button", { type: "button", class: "button", on: { click: () => close() } }, "Cancel");
    /** The cross in the upper right corner, like the one of the topology's detail panel: closes like Cancel. */
    const closeButton = h(
      "button",
      {
        type: "button",
        class: "password-dialog__close",
        title: "Close",
        aria: { label: "Close" },
        on: { click: () => close() },
      },
      icon("close"),
    );
    const el = h(
      "dialog",
      { class: "card card--accent password-dialog", aria: { labelledby: "password-dialog-title" } },
      h(
        "form",
        { class: "password-dialog__form", method: "dialog", on: { submit: (event) => confirm(event) } },
        closeButton,
        h("h2", { id: "password-dialog-title" }, PASSWORD_TITLE),
        h("p", { class: "password-dialog__text" }, PASSWORD_TEXT),
        h(
          "div",
          { class: "field" },
          h("label", { class: "admin-field__label", for: "password-dialog-input" }, "Password"),
          passwordInput,
          error,
        ),
        h("div", { class: "password-dialog__actions" }, cancelButton, confirmButton),
      ),
    );
    doc.body.append(el);
    const dialog = { el, input: passwordInput, error, confirmButton, cancelButton, confirming: false };
    /** Busy while the form is sent: the button is blue with the spinning circle, like "Sign in". */
    const busy = (on) => {
      confirmButton.disabled = on;
      cancelButton.disabled = on;
      confirmButton.classList.toggle("button--busy", on);
      if (on) {
        confirmButton.setAttribute("aria-busy", "true");
      } else {
        confirmButton.removeAttribute("aria-busy");
      }
    };
    const showError = (messages) => {
      error.textContent = messages ? messages.join(" ") : "";
      error.hidden = !messages;
      if (messages) {
        passwordInput.setAttribute("aria-invalid", "true");
      } else {
        passwordInput.removeAttribute("aria-invalid");
      }
    };
    function open() {
      passwordInput.value = "";
      showError(null);
      if (typeof el.showModal === "function") {
        el.showModal();
      } else {
        el.setAttribute("open", "");
      }
      passwordInput.focus();
    }
    function close() {
      if (typeof el.close === "function") {
        el.close();
      } else {
        el.removeAttribute("open");
        el.dispatchEvent(new Event("close"));
      }
    }
    async function confirm(event) {
      event.preventDefault(); // Not the browser's own closing of a method="dialog" form
      if (dialog.confirming) {
        return null;
      }
      if (!passwordInput.value) {
        // Not the browser's balloon of a required field: the same error line as a wrong password
        showError([PASSWORD_EMPTY]);
        passwordInput.focus();
        return null;
      }
      dialog.confirming = true;
      input(CURRENT_PASSWORD).value = passwordInput.value;
      busy(true);
      const result = await save();
      busy(false);
      dialog.confirming = false;
      if (!result && state.passwordErrors) {
        showError(state.passwordErrors);
        passwordInput.select();
        return null;
      }
      close();
      return result;
    }
    // Closed by Cancel, Esc or after saving: nothing of the password is kept
    el.addEventListener("close", () => {
      passwordInput.value = "";
      input(CURRENT_PASSWORD).value = "";
      showError(null);
    });
    return Object.assign(dialog, { open, close, confirm });
  }

  /** Follow the stream "profile" and the connection of the WebSocket. */
  function follow(liveSocket) {
    followConnection(liveSocket, win, (status) => {
      state.live = status;
      if (liveEl) {
        showLive(liveEl, state.live, null, LIVE_HINT);
      }
    });
    liveSocket.subscribe("profile", (data) => (state.saving ? (state.pending = data) : update(data)));
  }
}

export function autoMount(doc = globalThis.document) {
  const form = doc?.getElementById("profile-form");
  return form ? mount(form) : null;
}

autoMount();
