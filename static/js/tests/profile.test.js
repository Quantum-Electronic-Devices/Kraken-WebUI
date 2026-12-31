import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { NO_CHANGES } from "../lib/merge.js";
import { CONFIRMED_STATUS, LIVE_HINT, PASSWORD_OPTIONAL, autoMount, mount } from "../pages/profile.js";
import { PASSWORD_EMPTY, PASSWORD_TEXT } from "../lib/password_dialog.js";
import { LOST_REASON } from "../lib/live_line.js";
import { FakeLiveSocket, fakeFetch, fakeWindow, jsonResponse } from "./helpers.js";

const API_URL = "/api/profile/";
const CONFIRMATION_URL = "/api/profile/confirmation/";

const BASE = { first_name: "Alice", last_name: "Smith", email: "alice@example.com" };

/** A field like components/form_field.html renders it, with the server-side errors. */
function field(name, value, errors = []) {
  const error = errors.map((text) => `<span class="field__error">${text}</span>`).join("");
  const invalid = errors.length ? ' aria-invalid="true"' : "";
  return `<div class="field admin-field"><span class="admin-field__label"><label for="id_${name}">${name}</label></span>
    <input class="input" id="id_${name}" name="${name}" value="${value}"${invalid}>${error}</div>`;
}

/** The server-rendered page (templates/web/profile.html): `status` is the text next to the button, if any. */
function page({
  values = BASE,
  base = BASE,
  status = null,
  warning = false,
  errors = {},
  line = true,
  verified = null,
  role = null,
  username = null,
  mustChange = false,
} = {}) {
  const liveLine = line ? '<p id="live-line" class="live-line status-dot status-dot--ok">Live</p>' : "";
  const statusClass = `admin-status${warning ? " admin-status--warning" : ""}`;
  const statusText = status ? `<span class="${statusClass}" role="status">${status}</span>` : "";
  const usernameList =
    username === null ? "" : `<dl><div><dt>Username</dt><dd id="profile-username">${username}</dd></div></dl>`;
  const roleTag = `<span id="profile-role" class="tag role-tag--${role}">${role}</span>`;
  const roleList = role === null ? "" : `<dl><div><dt>Role</dt><dd>${roleTag}</dd></div></dl>`;
  document.body.innerHTML = `
    <form id="profile-form" class="admin-page profile" method="post" data-api-url="${API_URL}">${
      username === null ? "" : `<input type="text" name="username" value="${username}" hidden>`
    }
      ${Object.entries(base)
        .map(([name, value]) => `<input type="hidden" name="base_${name}" value="${value}">`)
        .join("")}<input type="hidden" name="password_nonce" value="nonce1">
      <div class="page-head">
        <div><h1>Profile</h1>${liveLine}</div>
        <div class="tabbar__actions">${statusText}
          <button class="button button--primary admin-save" type="submit">Save changes</button></div>
      </div>${mustChange ? '<div class="alert alert--warning" id="password-change-required" role="alert"></div>' : ""}
      <section><div class="admin-fields">${Object.entries(values)
        .map(([name, value]) => field(name, value, errors[name]))
        .join("")}${
        verified === null
          ? ""
          : `<p id="email-verification" data-url="${CONFIRMATION_URL}" data-verified="${verified}"></p>`
      }${field("current_password", "", errors.current_password)}</div></section>
      <section><h2>Password<span id="profile-password-sub">${mustChange ? "required" : PASSWORD_OPTIONAL}</span></h2>
        <div class="admin-fields">${["old_password", "new_password1", "new_password2"]
          .map((name) => field(name, "", errors[name]))
          .join("")}</div></section>
    </form>${usernameList}${roleList}`;
  return document.getElementById("profile-form");
}

const NOW = () => new Date("2026-12-15T13:05:00");

/** Mount the page with a fake socket; returns {form, state, socket, win, fetchFn, location}. */
function live({ api = {}, confirmation, ...options } = {}) {
  const form = page(options);
  const socket = new FakeLiveSocket();
  const win = fakeWindow();
  const fetchFn = fakeFetch({ [API_URL]: api, [CONFIRMATION_URL]: confirmation ?? {} });
  const location = { pathname: "/accounts/profile/", search: "", assigned: [] };
  location.assign = (url) => location.assigned.push(url);
  const state = mount(form, { socket, window: win, now: NOW, fetchFn, location });
  return { form, state, socket, win, fetchFn, location };
}

const value = (form, name) => form.elements.namedItem(name).value;
/** Type into an input, like the user. */
const type = (form, name, text) => {
  const input = form.elements.namedItem(name);
  input.value = text;
  input.dispatchEvent(new Event("input", { bubbles: true }));
};
const changed = (form, name) => form.elements.namedItem(name).classList.contains("input--changed");
const fieldOf = (form, name) => form.elements.namedItem(name).closest(".admin-field");

/** Saves a new email address: confirms the dialog with a password. */
async function confirmed(state, password = "secret") {
  await state.save();
  state.passwordDialog.input.value = password;
  return state.passwordDialog.confirm(new Event("submit"));
}

describe("profile page", () => {
  it("mounts automatically only when the form is present", () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    assert.equal(autoMount(undefined), null);
    page();
    const state = autoMount(document);
    // Without the socket URL there is no socket: the page works without live updates
    assert.equal(state.saveButton.disabled, false);
    assert.equal(state.status.textContent, "");
    // The banner tells the time of the change
    document.getElementById("profile-form").elements.namedItem("first_name").value = "Ally";
    state.merge({ last_name: "Jones" });
    assert.match(state.banner.textContent, /Your profile was changed at \d\d:\d\d:\d\d while/);
  });

  it("follows the stream and shows the connection on the live line", () => {
    const { socket, win } = live();
    assert.deepEqual(socket.streams, ["profile"]);
    const line = document.getElementById("live-line");
    socket.setState("lost");
    assert.equal(line.textContent, "Live updates unavailable");
    assert.equal(line.title, LOST_REASON);
    socket.setState("open");
    assert.equal(line.textContent, "Live");
    assert.equal(line.title, LIVE_HINT);
    // Leaving the page closes the socket: that is no lost connection
    win.fire("beforeunload");
    socket.setState("lost");
    assert.equal(line.textContent, "Live");
    socket.setState("open");
    assert.equal(line.title, LIVE_HINT);
  });

  it("works without the live line and without a window", () => {
    const form = page({ line: false });
    const socket = new FakeLiveSocket();
    mount(form, { socket, window: null });
    socket.setState("lost");
    assert.equal(document.getElementById("live-line"), null);
  });

  it("ignores the current values, sent when it subscribes", async () => {
    const { form, state, socket } = live({ status: "Saved." });
    type(form, "first_name", "Ally");
    await socket.update("profile", { ...BASE });
    await socket.update("profile", {});
    assert.equal(value(form, "first_name"), "Ally");
    assert.equal(state.status.textContent, "Saved.");
    assert.equal(state.banner.hidden, true);
  });

  it("shows a new role under Account at once", async () => {
    const { form, socket } = live({ role: "viewer" });
    const role = form.ownerDocument.getElementById("profile-role");
    await socket.update("profile", { ...BASE, role: "admin" });
    assert.equal(role.textContent, "admin");
    assert.equal(role.className, "tag role-tag--admin");
    await socket.update("profile", { ...BASE }); // Without a role it is left alone
    assert.equal(role.textContent, "admin");
  });

  it("works without the role on the page", async () => {
    const { form, socket } = live();
    await socket.update("profile", { ...BASE, role: "admin", username: "ally" });
    assert.equal(form.ownerDocument.getElementById("profile-role"), null);
    assert.equal(form.ownerDocument.getElementById("profile-username"), null);
  });

  it("shows a new username under Account at once, also to the password managers", async () => {
    const { form, socket, state } = live({ username: "alice" });
    const username = form.ownerDocument.getElementById("profile-username");
    await socket.update("profile", { ...BASE, username: "ally" });
    assert.equal(username.textContent, "ally");
    assert.equal(form.elements.namedItem("username").value, "ally");
    assert.equal(state.banner.hidden, true, "not a change of the form");
    await socket.update("profile", { ...BASE }); // Without a username it is left alone
    assert.equal(username.textContent, "ally");
  });

  it("takes the changes into an untouched form, without a banner", async () => {
    const { form, state, socket } = live({ status: "Saved." });
    await socket.update("profile", { ...BASE, last_name: "Jones" });
    assert.equal(value(form, "last_name"), "Jones");
    assert.equal(value(form, "base_last_name"), "Jones");
    assert.ok(fieldOf(form, "last_name").classList.contains("admin-updated"));
    assert.equal(fieldOf(form, "last_name").querySelector(".admin-updated-tag").textContent, "updated");
    // An earlier "Saved" no longer applies
    assert.equal(state.status.textContent, "");
    assert.equal(state.banner.hidden, true);
    // Changed again: one tag
    await socket.update("profile", { ...BASE, last_name: "Brown" });
    assert.equal(fieldOf(form, "last_name").querySelectorAll(".admin-updated-tag").length, 1);
    // The next edit removes the mark
    type(form, "last_name", "Smith");
    assert.equal(fieldOf(form, "last_name").classList.contains("admin-updated"), false);
    assert.equal(fieldOf(form, "last_name").querySelector(".admin-updated-tag"), null);
  });

  it("keeps the edits and takes the other changes, with a banner", async () => {
    const { form, state, socket } = live();
    type(form, "first_name", "Ally");
    await socket.update("profile", { ...BASE, last_name: "Jones" });
    assert.equal(value(form, "first_name"), "Ally");
    assert.equal(value(form, "last_name"), "Jones");
    assert.equal(state.banner.hidden, false);
    assert.match(state.banner.textContent, /Your profile was changed at 13:05:00 while you were editing\./);
    assert.match(state.banner.textContent, /1 field you did not touch was updated to the new value\./);
    assert.equal(state.saveButton.disabled, false);
    state.banner.querySelector(".admin-dismiss").click();
    assert.equal(state.banner.hidden, true);
  });

  it("shows a conflict for a field both changed, which blocks saving until resolved", async () => {
    const { form, state, socket } = live({ errors: { first_name: ["Changed meanwhile."] } });
    type(form, "first_name", "Ally");
    type(form, "email", "me@example.com");
    await socket.update("profile", { ...BASE, first_name: "Alicia", email: "" });
    const first = fieldOf(form, "first_name");
    assert.ok(first.classList.contains("admin-conflict"));
    // The server-side error of the last save is outdated
    assert.equal(first.querySelector(".field__error"), null);
    assert.equal(form.elements.namedItem("first_name").hasAttribute("aria-invalid"), false);
    assert.equal(first.querySelector(".admin-theirs").textContent.startsWith("Someone else setAlicia"), true);
    assert.equal(fieldOf(form, "email").querySelector(".admin-theirs__value").textContent, "empty");
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.status.textContent, "Resolve 2 conflicts to save");
    assert.ok(state.status.classList.contains("admin-status--warning"));
    assert.match(state.banner.textContent, /2 fields you changed were also changed by someone else/);
    // The base is the new version: the server keeps the value the user picks
    assert.equal(value(form, "base_first_name"), "Alicia");
    // Nothing is saved while conflicts are open
    assert.equal(await state.save(), null);
    state.banner.querySelector(".admin-review").click();
    assert.equal(document.activeElement, form.elements.namedItem("first_name"));

    first.querySelector(".admin-use-theirs").click();
    assert.equal(value(form, "first_name"), "Alicia");
    assert.equal(first.classList.contains("admin-conflict"), false);
    assert.equal(state.status.textContent, "Resolve 1 conflict to save");
    assert.equal(state.banner.hidden, false);
    fieldOf(form, "email").querySelector(".admin-keep-mine").click();
    assert.equal(value(form, "email"), "me@example.com");
    assert.equal(state.saveButton.disabled, false);
    assert.equal(state.status.textContent, "");
    assert.equal(state.banner.hidden, true);
  });

  it("replaces a conflict that changes again, and drops one the user typed in", async () => {
    const { form, state, socket } = live();
    type(form, "first_name", "Ally");
    type(form, "last_name", "Doe");
    await socket.update("profile", { ...BASE, first_name: "Alicia", last_name: "Jones" });
    assert.equal(state.conflicts.size, 2);
    // The user types in the other version of one; the other one changes again
    type(form, "last_name", "Jones");
    await socket.update("profile", { ...BASE, first_name: "Alix", last_name: "Jones" });
    // Nothing new for the last name (the base is "Jones" now), the first name conflicts with the newer value
    assert.equal(fieldOf(form, "first_name").querySelectorAll(".admin-theirs").length, 1);
    assert.equal(fieldOf(form, "first_name").querySelector(".admin-theirs__value").textContent, "Alix");
    await socket.update("profile", { ...BASE, first_name: "Ally", last_name: "Jones" });
    // Both changed alike now: no conflict left
    assert.equal(state.conflicts.size, 1);
    assert.equal(fieldOf(form, "first_name").classList.contains("admin-conflict"), false);
  });

  it("ends a conflict when the user typed in the other version and it changes again", async () => {
    const { form, state, socket } = live();
    type(form, "first_name", "Ally");
    await socket.update("profile", { ...BASE, first_name: "Alicia" });
    type(form, "first_name", "Alicia");
    await socket.update("profile", { ...BASE, first_name: "Alix" });
    assert.equal(value(form, "first_name"), "Alix");
    assert.equal(state.conflicts.size, 0);
    assert.equal(fieldOf(form, "first_name").querySelector(".admin-theirs"), null);
  });

  it("discards the edits for the new version, keeping the passwords", async () => {
    const { form, state, socket } = live();
    type(form, "first_name", "Ally");
    type(form, "old_password", "secret");
    await socket.update("profile", { ...BASE, first_name: "Alicia", last_name: "Jones" });
    state.banner.querySelector(".admin-discard").click();
    assert.equal(value(form, "first_name"), "Alicia");
    assert.equal(value(form, "last_name"), "Jones");
    assert.equal(value(form, "old_password"), "secret");
    assert.equal(fieldOf(form, "last_name").classList.contains("admin-updated"), false);
    assert.equal(form.querySelector(".admin-theirs"), null);
    assert.equal(state.conflicts.size, 0);
    assert.equal(state.banner.hidden, true);
    assert.equal(state.saveButton.disabled, false);
  });

  it("marks the changed inputs like the admin page, and asks before leaving with changes", () => {
    const { form, state } = live({ status: "Not saved: correct the marked fields.", warning: true });
    // The result of a failed save without the script stays
    assert.equal(state.status.textContent, "Not saved: correct the marked fields.");
    assert.equal(changed(form, "first_name"), false);
    type(form, "first_name", "Ally");
    assert.equal(changed(form, "first_name"), true);
    const event = { preventDefault() {}, returnValue: undefined };
    state.unloadHandler(event);
    assert.equal(event.returnValue, "");
    type(form, "first_name", "Alice");
    assert.equal(changed(form, "first_name"), false);
    type(form, "new_password1", "x");
    assert.equal(changed(form, "new_password1"), true);
    assert.equal(changed(form, "new_password2"), false);
  });

  it("saves nothing without changes", async () => {
    const { state, fetchFn } = live();
    assert.equal(await state.save(), null);
    assert.equal(state.status.textContent, NO_CHANGES);
    assert.equal(fetchFn.calls.length, 0);
  });

  it("saves without leaving the page and shows the result next to the button", async () => {
    const values = { ...BASE, first_name: "Ally", last_name: "Jones" };
    let release;
    const api = () =>
      new Promise((resolve) => {
        release = () =>
          resolve(
            jsonResponse({
              message: "Saved, the password was changed",
              values,
              password_changed: true,
              password_nonce: "nonce2",
            }),
          );
      });
    const { form, state, socket, fetchFn } = live({ api, errors: { email: ["Old error."] } });
    type(form, "first_name", "Ally");
    type(form, "old_password", "secret");
    const submit = new Event("submit", { cancelable: true });
    form.dispatchEvent(submit);
    assert.equal(submit.defaultPrevented, true);
    assert.equal(state.saveButton.disabled, true);
    // The errors of the last save are gone
    assert.equal(form.querySelector(".field__error"), null);
    const { init } = fetchFn.calls[0];
    assert.equal(init.method, "PATCH");
    assert.deepEqual(JSON.parse(init.body), {
      ...BASE,
      first_name: "Ally",
      base_first_name: "Alice",
      base_last_name: "Smith",
      base_email: "alice@example.com",
      old_password: "secret",
      new_password1: "",
      new_password2: "",
      current_password: "",
      password_nonce: "nonce1",
    });
    // The own change arrives while saving, and a later one of someone else
    await socket.update("profile", values);
    await socket.update("profile", { ...values, email: "a@example.com" });
    assert.equal(state.banner.hidden, true);
    release();
    await new Promise((resolve) => setTimeout(resolve, 0));
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(state.saveButton.disabled, false);
    // The later change took the place of the result, like on the admin page
    assert.equal(state.status.textContent, "");
    assert.equal(value(form, "first_name"), "Ally");
    // The response had the change of the last name; the email is the later change
    assert.equal(value(form, "last_name"), "Jones");
    assert.equal(value(form, "base_last_name"), "Jones");
    assert.equal(value(form, "email"), "a@example.com");
    assert.equal(value(form, "old_password"), "");
    // The next new password needs another nonce
    assert.equal(value(form, "password_nonce"), "nonce2");
    assert.equal(changed(form, "first_name"), false);
    assert.equal(changed(form, "old_password"), false);
    // The new session key needs a new connection
    assert.equal(socket.renewals, 1);
  });

  it("removes the notice once the password an admin set is changed", async () => {
    const values = { ...BASE };
    const { form, state, socket } = live({
      mustChange: true,
      api: { message: "Saved, the password was changed", values, password_changed: true },
    });
    const note = document.getElementById("profile-password-sub");
    type(form, "old_password", "secret");
    await state.save();
    assert.equal(socket.renewals, 1);
    assert.equal(document.getElementById("password-change-required"), null);
    assert.equal(note.textContent, PASSWORD_OPTIONAL);
  });

  it("keeps the notice while the password is not changed", async () => {
    const values = { ...BASE, first_name: "Ally" };
    const { form, state } = live({ mustChange: true, api: { message: "Saved", values, password_changed: false } });
    type(form, "first_name", "Ally");
    await state.save();
    assert.notEqual(document.getElementById("password-change-required"), null);
    assert.equal(document.getElementById("profile-password-sub").textContent, "required");
  });

  it("asks for the current password in a dialog before saving a new email address", async () => {
    const values = { ...BASE, email: "ally@example.com" };
    const { form, state, fetchFn } = live({ api: { message: "Saved", values, password_changed: false } });
    const dialog = state.passwordDialog;
    // The field below the address is for pages without the script
    assert.equal(form.elements.namedItem("current_password").closest(".admin-field").hidden, true);
    type(form, "email", "ally@example.com");
    assert.equal(await state.save(), null);
    assert.equal(fetchFn.calls.length, 0);
    assert.ok(dialog.el.hasAttribute("open"));
    assert.equal(dialog.el.querySelector("p").textContent, PASSWORD_TEXT);
    assert.equal(dialog.el.querySelector("label").textContent, "Password");
    assert.equal(document.activeElement, dialog.input);
    // Without a password: the error line of a wrong one, not the browser's balloon, and nothing is sent
    assert.equal(dialog.input.required, false);
    assert.equal(await dialog.confirm(new Event("submit")), null);
    assert.equal(fetchFn.calls.length, 0);
    assert.equal(dialog.error.textContent, PASSWORD_EMPTY);
    assert.equal(dialog.error.hidden, false);
    assert.equal(dialog.input.getAttribute("aria-invalid"), "true");
    assert.ok(dialog.el.hasAttribute("open"));
    dialog.input.value = "secret";
    const result = await dialog.confirm(new Event("submit"));
    assert.deepEqual(result, { message: "Saved", values, password_changed: false });
    assert.equal(JSON.parse(fetchFn.calls[0].init.body).current_password, "secret");
    // Closed, nothing of the password is kept
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.equal(dialog.input.value, "");
    assert.equal(value(form, "current_password"), "");
  });

  it("confirms with the button of the dialog", async () => {
    const values = { ...BASE, email: "ally@example.com" };
    const { form, state, fetchFn } = live({ api: { message: "Saved", values, password_changed: false } });
    type(form, "email", "ally@example.com");
    await state.save();
    state.passwordDialog.input.value = "secret";
    state.passwordDialog.confirmButton.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(JSON.parse(fetchFn.calls[0].init.body).current_password, "secret");
    assert.equal(fetchFn.calls.length, 1); // The profile form itself is not sent
  });

  it("needs no password without an address", async () => {
    const values = { ...BASE, email: "" };
    const { form, state, fetchFn } = live({ api: { message: "Saved", values, password_changed: false } });
    type(form, "email", "");
    await state.save();
    assert.equal(fetchFn.calls.length, 1);
    assert.equal(state.passwordDialog.el.hasAttribute("open"), false);
  });

  it("asks for the password for the own address in another case", async () => {
    const { form, state, fetchFn } = live({ api: { message: "Saved", values: BASE, password_changed: false } });
    type(form, "email", BASE.email.toUpperCase());
    state.save();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(fetchFn.calls.length, 0);
    assert.equal(state.passwordDialog.el.hasAttribute("open"), true);
  });

  it("keeps the dialog open with the error of the password, and shows other errors on the page", async () => {
    const reply = (errors) => () =>
      jsonResponse(
        {
          error: "Not saved: correct the marked fields.",
          details: { errors, values: { ...BASE, email: "ally@example.com" }, merged: [], base: BASE },
        },
        422,
      );
    let errors = { current_password: ["The password is not correct."] };
    const { form, state } = live({ api: (...args) => reply(errors)(...args) });
    const dialog = state.passwordDialog;
    type(form, "email", "ally@example.com");
    await state.save();
    dialog.input.value = "wrong";
    assert.equal(await dialog.confirm(new Event("submit")), null);
    assert.ok(dialog.el.hasAttribute("open"));
    assert.equal(dialog.error.hidden, false);
    assert.equal(dialog.error.textContent, "The password is not correct.");
    assert.equal(dialog.input.getAttribute("aria-invalid"), "true");
    assert.equal(form.querySelectorAll(".field__error").length, 0); // Not on the page
    // Another error closes the dialog and is shown below its field
    errors = { email: ["The email address is already used by another user."] };
    await dialog.confirm(new Event("submit"));
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.equal(dialog.error.hidden, true);
    assert.equal(dialog.input.hasAttribute("aria-invalid"), false);
    assert.equal(form.querySelector(".field__error").textContent, "The email address is already used by another user.");
  });

  it("shows the dialog as busy while it saves, and ignores a second confirm", async () => {
    let finish;
    const values = { ...BASE, email: "ally@example.com" };
    const api = () => new Promise((resolve) => (finish = () => resolve(jsonResponse({ message: "Saved", values }))));
    const { form, state, fetchFn } = live({ api });
    const dialog = state.passwordDialog;
    type(form, "email", "ally@example.com");
    await state.save();
    dialog.input.value = "secret";
    const sent = dialog.confirm(new Event("submit"));
    assert.ok(dialog.confirmButton.disabled);
    assert.ok(dialog.cancelButton.disabled);
    assert.ok(dialog.confirmButton.classList.contains("button--busy"));
    assert.equal(dialog.confirmButton.getAttribute("aria-busy"), "true");
    assert.equal(await dialog.confirm(new Event("submit")), null);
    await new Promise((resolve) => setTimeout(resolve, 0));
    finish();
    await sent;
    assert.equal(fetchFn.calls.length, 1);
    assert.equal(dialog.confirmButton.disabled, false);
    assert.equal(dialog.confirmButton.classList.contains("button--busy"), false);
    assert.equal(dialog.confirmButton.hasAttribute("aria-busy"), false);
  });

  it("saves nothing when the dialog is cancelled, with the button or with Esc in a browser", async () => {
    const { form, state, fetchFn } = live();
    const dialog = state.passwordDialog;
    // A browser's modal dialog: Esc closes it, which fires "close"
    let modal = false;
    dialog.el.showModal = () => {
      modal = true;
      dialog.el.setAttribute("open", "");
    };
    dialog.el.close = () => {
      dialog.el.removeAttribute("open");
      dialog.el.dispatchEvent(new Event("close"));
    };
    type(form, "email", "ally@example.com");
    await state.save();
    assert.ok(modal);
    dialog.input.value = "secret";
    dialog.cancelButton.click();
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.equal(dialog.input.value, "");
    await state.save();
    dialog.input.value = "secret";
    dialog.el.close(); // Esc
    assert.equal(dialog.el.hasAttribute("open"), false);
    await state.save();
    // The cross in the upper right corner
    const cross = dialog.el.querySelector(".close-button");
    assert.ok(cross.querySelector("svg.icon.icon--close"));
    cross.click();
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.equal(fetchFn.calls.length, 0);
    assert.equal(value(form, "email"), "ally@example.com"); // The edit stays
    assert.equal(value(form, "current_password"), "");
  });

  it("saves the name without renewing the connection", async () => {
    const values = { ...BASE, first_name: "Ally" };
    const { form, state, socket } = live({ api: { message: "Saved", values, password_changed: false } });
    type(form, "first_name", "Ally");
    assert.deepEqual(await state.save(), { message: "Saved", values, password_changed: false });
    assert.equal(state.status.textContent, "Saved");
    assert.equal(socket.renewals, undefined);
  });

  it("shows the errors of the fields and the values taken from a change made meanwhile", async () => {
    const details = {
      errors: { email: ["Already used."], new_password2: ["The passwords differ."], __all__: ["Try again."] },
      values: { ...BASE, last_name: "Jones" },
      merged: ["last_name"],
      base: { ...BASE, last_name: "Jones" },
    };
    const api = () => jsonResponse({ error: "Not saved: correct the marked fields.", details }, 422);
    const { form, state } = live({ api });
    type(form, "email", "bob@example.com");
    type(form, "new_password1", "secret");
    assert.equal(await confirmed(state), null);
    assert.equal(state.status.textContent, "Not saved: correct the marked fields.");
    assert.ok(state.status.classList.contains("admin-status--warning"));
    assert.equal(fieldOf(form, "email").querySelector(".field__error").textContent, "Already used.");
    assert.equal(form.elements.namedItem("email").getAttribute("aria-invalid"), "true");
    assert.equal(fieldOf(form, "new_password2").querySelector(".field__error").textContent, "The passwords differ.");
    assert.equal(form.querySelector(".profile-errors").textContent, "Try again.");
    assert.ok(form.querySelector(".profile-errors .icon--cross"));
    assert.equal(value(form, "last_name"), "Jones");
    assert.equal(value(form, "base_last_name"), "Jones");
    assert.ok(fieldOf(form, "last_name").classList.contains("admin-updated"));
    assert.equal(value(form, "email"), "bob@example.com");
    assert.equal(changed(form, "email"), true);
    // The next save starts without them
    await confirmed(state);
    assert.equal(form.querySelectorAll(".profile-errors").length, 1);
    assert.equal(fieldOf(form, "email").querySelectorAll(".field__error").length, 1);
  });

  it("goes to the login page when the session expired, and shows other errors next to the button", async () => {
    let status = 401;
    const api = () => jsonResponse({ error: status === 401 ? "Authentication required." : "Server error" }, status);
    const { form, state, location } = live({ api });
    type(form, "first_name", "Ally");
    await state.save();
    assert.deepEqual(location.assigned, ["/accounts/login/?next=%2Faccounts%2Fprofile%2F"]);
    status = 500;
    await state.save();
    assert.equal(state.status.textContent, "Server error");
    assert.ok(state.status.classList.contains("admin-status--warning"));
    assert.equal(value(form, "first_name"), "Ally");
  });

  it("shows whether the stored email address is confirmed and mails the link again", async () => {
    let answer = jsonResponse({ message: "Sent the link to alice@example.com" });
    const { state, location } = live({ verified: "false", confirmation: () => answer });
    const verification = document.getElementById("email-verification");
    assert.equal(verification.hidden, false);
    assert.equal(
      verification.textContent,
      "Not confirmed yet: open the link sent to alice@example.com.Send the link again",
    );
    const button = verification.querySelector(".profile-verification__resend");
    button.click();
    assert.equal(button.disabled, true);
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(button.disabled, false);
    assert.equal(state.status.textContent, "Sent the link to alice@example.com");
    answer = jsonResponse({ error: "Cannot send the link now. Try again later or ask an admin." }, 409);
    await state.resend();
    assert.equal(state.status.textContent, "Cannot send the link now. Try again later or ask an admin.");
    assert.ok(state.status.classList.contains("admin-status--warning"));
    answer = jsonResponse({ error: "Authentication required." }, 401);
    await state.resend();
    assert.deepEqual(location.assigned, ["/accounts/login/?next=%2Faccounts%2Fprofile%2F"]);
    // Confirmed in another tab: the stream tells. The last text tells no longer to open the link.
    await state.resend();
    answer = jsonResponse({ message: "Sent the link to alice@example.com" });
    await state.resend();
    state.update({ ...BASE, email_verified: false });
    assert.equal(state.status.textContent, "Sent the link to alice@example.com", "not confirmed yet");
    state.update({ ...BASE, email_verified: true });
    assert.equal(state.status.textContent, CONFIRMED_STATUS);
    assert.equal(verification.textContent, "Confirmed");
    assert.ok(verification.classList.contains("profile-verification--ok"));
    // Without an address there is nothing to confirm; a change without the flag leaves it alone
    state.update({ ...BASE, email: "", email_verified: true });
    assert.equal(verification.hidden, true);
    state.update({ ...BASE, last_name: "Jones" });
    assert.equal(verification.hidden, true);
  });

  it("shows the state of a saved address", async () => {
    const values = { ...BASE, email: "new@example.com" };
    const { form, state } = live({
      verified: "true",
      api: { message: "Saved · open the link sent to new@example.com to confirm it", values, email_verified: false },
    });
    assert.equal(document.getElementById("email-verification").textContent, "Confirmed");
    type(form, "email", "new@example.com");
    await confirmed(state);
    assert.equal(
      document.getElementById("email-verification").textContent,
      "Not confirmed yet: open the link sent to new@example.com.Send the link again",
    );
    // Confirmed: the text of the save no longer tells to open the link
    state.update({ ...values, email_verified: true });
    assert.equal(state.status.textContent, CONFIRMED_STATUS);
    assert.equal(document.getElementById("email-verification").textContent, "Confirmed");
  });

  it("keeps the text of a later save when the address is confirmed", async () => {
    const values = { ...BASE, email: "new@example.com" };
    const { form, state } = live({
      verified: "true",
      api: { message: "Saved · open the link sent to new@example.com to confirm it", values, email_verified: false },
    });
    type(form, "email", "new@example.com");
    await confirmed(state);
    await state.save(); // no changes: a text that says nothing about the link
    assert.equal(state.status.textContent, NO_CHANGES);
    state.update({ ...values, email_verified: true });
    assert.equal(state.status.textContent, NO_CHANGES);
  });
});
