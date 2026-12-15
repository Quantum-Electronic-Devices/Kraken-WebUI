import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { LIVE_HINT, LOST_REASON, autoMount, mount } from "../pages/profile.js";
import { FakeLiveSocket } from "./helpers.js";

const BASE = { first_name: "Alice", last_name: "Smith", email: "alice@example.com" };

/** A field like components/form_field.html renders it, with the server-side errors. */
function field(name, value, errors = []) {
  const error = errors.map((text) => `<span class="field__error">${text}</span>`).join("");
  return `<div class="field admin-field"><span class="admin-field__label"><label for="id_${name}">${name}</label></span>
    <input class="input" id="id_${name}" name="${name}" value="${value}"${errors.length ? ' aria-invalid="true"' : ""}>${error}</div>`;
}

/** The server-rendered page (templates/web/profile.html): `status` is the text next to the button, if any. */
function page({ values = BASE, base = BASE, status = null, errors = {}, line = true } = {}) {
  document.body.innerHTML = `
    <form id="profile-form" class="admin-page profile" method="post">
      ${Object.entries(base)
        .map(([name, value]) => `<input type="hidden" name="base_${name}" value="${value}">`)
        .join("")}
      <div class="page-head">
        <div><h1>Profile</h1>${line ? '<p id="live-line" class="live-line status-dot status-dot--ok">Live</p>' : ""}</div>
        <div class="tabbar__actions">${status ? `<span class="admin-status" role="status">${status}</span>` : ""}
          <button class="button button--primary admin-save" type="submit">Save changes</button></div>
      </div>
      ${Object.entries(values)
        .map(([name, value]) => field(name, value, errors[name]))
        .join("")}
      <input type="password" name="old_password" value="">
    </form>`;
  return document.getElementById("profile-form");
}

function fakeWindow() {
  return {
    handlers: [],
    addEventListener(name, fn) {
      this.handlers.push([name, fn]);
    },
    fire(name) {
      for (const [type, fn] of this.handlers) {
        if (type === name) {
          fn();
        }
      }
    },
  };
}

const NOW = () => new Date("2026-12-15T13:05:00");

/** Mount the page with a fake socket; returns {form, state, socket, win}. */
function live(options = {}) {
  const form = page(options);
  const socket = new FakeLiveSocket();
  const win = fakeWindow();
  const state = mount(form, { socket, window: win, now: NOW });
  return { form, state, socket, win };
}

const value = (form, name) => form.elements.namedItem(name).value;
const type = (form, name, text) => (form.elements.namedItem(name).value = text);
const fieldOf = (form, name) => form.elements.namedItem(name).closest(".admin-field");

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
    // Enter in an input does not submit while conflicts are open
    const submit = new Event("submit", { cancelable: true });
    form.dispatchEvent(submit);
    assert.equal(submit.defaultPrevented, true);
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
    const again = new Event("submit", { cancelable: true });
    form.dispatchEvent(again);
    assert.equal(again.defaultPrevented, false);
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
});
