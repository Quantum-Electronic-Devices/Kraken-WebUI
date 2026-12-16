/**
 * The profile page (templates/web/profile.html), like the admin settings page (pages/admin_settings.js): the server
 * renders the form, and this script saves it without leaving the page and merges the changes made meanwhile into it.
 *
 * Changed inputs are marked. "Save changes" sends the form to `PATCH api/profile/` (web.views.profile_api), unless
 * nothing changed, and shows the result next to the button; the errors of the fields are shown below them. Without the
 * script, the form is posted to the page.
 *
 * The page follows the stream "profile" of the WebSocket: the name and the email address of the user, sent whenever
 * someone, e.g. an admin, saves them. The new values are merged three-way (config/merge.js) with the values the page was
 * loaded with (the hidden `base_<field>` inputs) and the inputs: fields the user did not touch take the new value,
 * fields only the user changed keep theirs, and fields both changed to different values are conflicts: the user picks
 * "Use theirs" or "Keep mine" for each before saving. The base inputs then hold the new values, so that the server
 * keeps the values of the form (see web.forms.ProfileForm, which merges the same way if the page was not live).
 *
 * The "Live" line under the title shows whether the page follows the changes.
 */

import { ApiError, sendJSON } from "../lib/api.js";
import { h } from "../lib/dom.js";
import { showLive } from "../lib/live_line.js";
import { sharedSocket } from "../lib/socket.js";
import { guardUnload, handleAuthError, plural } from "../admin/common.js";
import { bannerSummary, displayValue, sameValue, threeWay } from "../config/merge.js";
import { clockTime } from "../config/stream.js";

/** The fields that are merged, the inputs of the same names. */
export const FIELDS = ["first_name", "last_name", "email"];
/** The fields of the password change, changed if filled in. */
export const PASSWORDS = ["old_password", "new_password1", "new_password2"];
/** The text next to the save button if nothing changed. */
export const NO_CHANGES = "No changes to save";
/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT =
  "Changes saved elsewhere, e.g. by an admin, are merged into the form as soon as they are saved.";
/** The reason shown while the WebSocket is disconnected. */
export const LOST_REASON = "The connection to the server was lost, reconnecting …";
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
  const banner = h("div", { class: "alert alert--warning admin-banner", role: "alert", hidden: true });
  form.querySelector(".page-head").after(banner);
  const liveEl = doc.getElementById("live-line");
  const verificationEl = doc.getElementById("email-verification");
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
  };

  /** The text next to the save button; `kind` "warning" instead of the green of "Saved". */
  const setStatus = (text, kind = null) => {
    status.textContent = text;
    status.className = ["admin-status", kind ? `admin-status--${kind}` : null].filter(Boolean).join(" ");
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
  /** Save is disabled while saving and while conflicts are unresolved. */
  const refresh = () => {
    const count = state.conflicts.size;
    saveButton.disabled = state.saving || count > 0;
    if (count) {
      setStatus(`Resolve ${plural(count, "conflict")} to save`, "warning");
    } else if (state.resolveShown) {
      setStatus("");
    }
    state.resolveShown = count > 0;
    reviewButton.hidden = count === 0;
    dismissButton.hidden = count > 0;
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
    const box = h(
      "div",
      { class: "admin-theirs" },
      h("strong", { class: "admin-theirs__who" }, `${SOMEONE.charAt(0).toUpperCase()}${SOMEONE.slice(1)} set`),
      h("code", { class: "admin-theirs__value" }, value === "" ? "empty" : displayValue(value)),
      h(
        "span",
        { class: "admin-theirs__actions" },
        h(
          "button",
          {
            type: "button",
            class: "button button--small admin-use-theirs",
            on: { click: () => ((input(name).value = value), resolve(name), markChanged()) },
          },
          "Use theirs",
        ),
        h(
          "button",
          { type: "button", class: "button button--small admin-keep-mine", on: { click: () => resolve(name) } },
          "Keep mine",
        ),
      ),
    );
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
      banner.hidden = false;
      banner.replaceChildren(
        h(
          "div",
          { class: "admin-banner__body" },
          h("strong", {}, `Your profile was changed at ${clockTime(now().toISOString())} while you were editing.`),
          " ",
          bannerSummary(SOMEONE, { conflicts: state.conflicts.size, taken: result.take.length }),
        ),
        h("div", { class: "admin-banner__actions" }, reviewButton, discardButton, dismissButton),
      );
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
  /** A profile saved elsewhere: merge it into the form and show whether its address is confirmed. */
  const update = (data) => {
    merge(data);
    if ("email_verified" in data) {
      showVerification(data.email, data.email_verified);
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

  async function save() {
    if (state.saving || state.conflicts.size) {
      return null;
    }
    clearErrors();
    if (!hasChanges()) {
      setStatus(NO_CHANGES);
      return null;
    }
    const names = [...FIELDS, ...FIELDS.map((name) => `base_${name}`), ...PASSWORDS];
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
  const reviewButton = h(
    "button",
    {
      type: "button",
      class: "button button--small admin-review",
      on: { click: () => input(state.conflicts.keys().next().value).focus() },
    },
    "Review conflicts",
  );
  const discardButton = h(
    "button",
    { type: "button", class: "button button--small admin-discard", on: { click: discard } },
    "Discard mine, load theirs",
  );
  const dismissButton = h(
    "button",
    { type: "button", class: "button button--small admin-dismiss", on: { click: () => (banner.hidden = true) } },
    "Dismiss",
  );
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
    unloadHandler: guardUnload(win, hasChanges),
  });
  if (socket) {
    follow(socket);
  }
  return state;

  /** Follow the stream "profile" and the connection of the WebSocket. */
  function follow(liveSocket) {
    let leaving = false;
    win?.addEventListener("beforeunload", () => (leaving = true));
    liveSocket.onState((connection) => {
      // The socket is closed when the page is left: that is no lost connection (see pages/header.js)
      if (leaving && connection === "lost") {
        return;
      }
      state.live = connection === "open" ? { live: true } : { live: false, reason: LOST_REASON };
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
