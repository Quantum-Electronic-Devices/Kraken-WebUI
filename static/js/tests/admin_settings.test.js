import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { LIVE_HINT, LOST_REASON, autoMount, changedMeanwhile, lastChange, mount } from "../pages/admin_settings.js";
import { formatDateTime } from "../lib/format.js";
import { SETTINGS_URL, TEST_OK, TEST_URL, data } from "./admin_fixtures.js";
import { FakeLiveSocket, fakeFetch, jsonResponse, tick } from "./helpers.js";

/** The server-rendered page: the title, with the "Live" line if `line` has its attributes, and the mount element. */
function page(line = null) {
  document.body.replaceChildren();
  const head = document.createElement("div");
  head.className = "page-head";
  const h1 = document.createElement("h1");
  h1.textContent = "Admin";
  head.append(h1);
  if (line) {
    const el = document.createElement("p");
    el.id = "live-line";
    for (const [name, value] of Object.entries(line)) {
      el.setAttribute(name, value);
    }
    head.append(el);
  }
  document.body.append(head);
  const root = document.createElement("div");
  root.id = "admin-settings";
  Object.assign(root.dataset, { settingsUrl: SETTINGS_URL, testUrl: TEST_URL, settingsPageUrl: "/admin/settings/", usersPageUrl: "/admin/users/", userCount: "4", currentUserId: "1" });
  document.body.append(root);
  return root;
}

function fakeLocation() {
  const location = { pathname: "/admin/settings/", search: "", assigned: [] };
  location.assign = (url) => location.assigned.push(url);
  return location;
}

function fakeWindow() {
  return { handlers: [], addEventListener(name, fn) { this.handlers.push([name, fn]); } };
}

const deps = (fetchFn, extra = {}) => ({ fetchFn, location: fakeLocation(), document: { cookie: "kraken_csrftoken=t" }, window: fakeWindow(), ...extra });
const type = (input, value) => {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
};
const click = (el) => el.dispatchEvent(new Event("click", { bubbles: true }));
const control = (root, name) => root.querySelector(`[data-field="${name}"] .input`);
const errorOf = (root, name) => root.querySelector(`[data-field="${name}"] .field__error`);
const section = (root, group) => root.querySelector(`[data-group="${group}"]`);

describe("admin settings page", () => {
  it("describes the last change", () => {
    assert.equal(lastChange({ updated_at: null, updated_by: null }), null);
    assert.deepEqual(lastChange({ updated_at: "2026-12-02T13:50:00Z", updated_by: "pbaus" }), { at: "2026-12-02T13:50:00Z", user: "pbaus", outside: false });
    assert.deepEqual(lastChange({ updated_at: "2026-12-02T13:50:00Z" }), { at: "2026-12-02T13:50:00Z", user: null, outside: false });
    assert.match(changedMeanwhile({ updated_by: "bob" }), /^The settings were changed by bob meanwhile\./);
    assert.match(changedMeanwhile({ updated_by: null }), /^The settings were changed meanwhile\./);
  });

  it("renders the sections generically from the groups", async () => {
    const root = page();
    const state = await mount(root, deps(fakeFetch({ [SETTINGS_URL]: data().settings })));
    const titles = [...root.querySelectorAll(".admin-section h2")].map((h2) => h2.firstChild.textContent);
    assert.deepEqual(titles, ["Kraken config", "MQTT broker", "Web interface"]);
    assert.equal(root.querySelectorAll(".admin-test").length, 2);
    assert.equal(section(root, "web").querySelector(".admin-test"), null);
    assert.equal(root.querySelector(".tabs__tab[aria-current=page]").textContent, "Service settings");
    assert.equal(root.querySelector(".tabbar__actions .admin-save").textContent, "Save changes");
    const live = document.getElementById("live-line");
    assert.equal(live.previousElementSibling.tagName, "H1");
    assert.match(live.textContent, /^Live · last change \d{4}-\d\d-\d\d \d\d:\d\d by pbaus$/);
    assert.equal(live.title, LIVE_HINT);
    assert.equal(root.querySelectorAll(".admin-legend .source-tag").length, 3);
    assert.equal(control(root, "mqtt_hosts").disabled, true);
    assert.equal(control(root, "log_level").value, "WARNING");
    assert.ok(root.querySelector(".admin-startup"));
    assert.equal(state.hasChanges(), false);
    assert.equal(state.unloadHandler !== undefined, true);
  });

  it("saves only the changed fields and renders the response", async () => {
    const root = page();
    const saved = data().settings;
    saved.fields.find((field) => field.name === "config_db_timeout").value = 5;
    saved.fields.find((field) => field.name === "config_db_timeout").source = "ui";
    const fetchFn = fakeFetch({ [SETTINGS_URL]: (url, init) => jsonResponse(init.method === "PATCH" ? saved : data().settings) });
    const state = await mount(root, deps(fetchFn));
    assert.equal(await state.save(), null);
    assert.equal(state.status.textContent, "No changes to save");
    type(control(root, "config_db_timeout"), "5");
    type(root.querySelector("[data-field=mqtt_password] input"), "new");
    root.querySelector("[data-field=mqtt_password] .admin-secret__apply").click();
    assert.equal(state.hasChanges(), true);
    click(state.saveButton);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    assert.deepEqual(JSON.parse(patch.init.body), { config_db_timeout: 5, mqtt_password: "new" });
    assert.equal(patch.init.headers["X-CSRFToken"], "t");
    assert.equal(state.status.textContent, "Saved");
    assert.equal(root.querySelector("[data-field=config_db_timeout] .source-tag").textContent, "set here");
    assert.equal(state.hasChanges(), false);
    assert.equal(state.saveButton.disabled, false);
  });

  it("shows 422 errors under the fields and unknown ones in the alert", async () => {
    const root = page();
    const { body } = data().settings_422;
    body.details.nope = ["Unknown setting."];
    const fetchFn = fakeFetch({ [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse(body, 422) : jsonResponse(data().settings)) });
    const state = await mount(root, deps(fetchFn));
    type(control(root, "config_db_host"), "nope");
    assert.equal(await state.save(), null);
    assert.equal(errorOf(root, "config_db_host").textContent, "Must be a MongoDB connection string starting with mongodb:// or mongodb+srv://.");
    assert.equal(errorOf(root, "realtime_history_size").hidden, false);
    assert.equal(state.alert.hidden, false);
    assert.equal(state.alert.textContent, "Some settings are invalid. nope: Unknown setting.");
    // A 422 without details only shows the message
    const second = await mount(page(), deps(fakeFetch({ [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse({ error: "Invalid." }, 422) : jsonResponse(data().settings)) })));
    type(control(document.body, "config_db_host"), "x");
    await second.save();
    assert.equal(second.alert.textContent, "Invalid.");
  });

  it("keeps the masked password of the host and locks the credentials while typing", async () => {
    const root = page();
    const initial = data().settings_host_credentials;
    const invalid = data().host_credentials_422;
    const fetchFn = fakeFetch({ [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse(invalid, 422) : jsonResponse(initial)) });
    const state = await mount(root, deps(fetchFn));
    const host = control(root, "config_db_host");
    assert.equal(host.value, "mongodb://kraken:********@db.example.com:27017/sensor_config?authSource=admin");
    assert.equal(control(root, "config_db_username").disabled, true);
    assert.equal(state.hasChanges(), false);
    type(host, "mongodb://db.example.com/sensor_config");
    assert.equal(control(root, "config_db_username").disabled, false);
    type(control(root, "config_db_username"), "kraken");
    type(host, "mongodb://admin:********@db.example.com:27017/sensor_config");
    assert.equal(control(root, "config_db_username").value, "admin");
    await state.save();
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    // The masked password is sent as shown; the server keeps the stored one only for an otherwise unchanged host
    assert.deepEqual(JSON.parse(patch.init.body), { config_db_host: "mongodb://admin:********@db.example.com:27017/sensor_config" });
    assert.match(errorOf(root, "config_db_host").textContent, /only kept if nothing else/);
  });

  it("shows 409 and other errors in the alert", async () => {
    const root = page();
    const conflict = data().settings_409;
    const fetchFn = fakeFetch({ [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse(conflict.body, conflict.status) : jsonResponse(data().settings)) });
    const state = await mount(root, deps(fetchFn));
    type(control(root, "config_db_name"), "other");
    await state.save();
    assert.match(state.alert.textContent, /set by environment variables and cannot be changed here: mqtt_hosts/);
    assert.equal(state.status.textContent, "");
  });

  it("redirects to the login page when the session expired", async () => {
    const root = page();
    const location = fakeLocation();
    const fetchFn = fakeFetch({ [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse({ error: "Authentication required." }, 401) : jsonResponse(data().settings)) });
    const state = await mount(root, deps(fetchFn, { location }));
    type(control(root, "config_db_name"), "other");
    await state.save();
    assert.equal(location.assigned.length, 1);
    assert.equal(state.alert.hidden, true);
    const failed = await mount(page(), deps(async () => jsonResponse({ error: "Authentication required." }, 401), { location }));
    assert.equal(failed, null);
    assert.equal(location.assigned.length, 2);
  });

  it("shows loading errors", async () => {
    const root = page();
    assert.equal(await mount(root, deps(async () => jsonResponse({ error: "Only administrators may use the admin settings." }, 403))), null);
    assert.equal(root.querySelector(".alert--error").textContent, "Only administrators may use the admin settings.");
  });

  it("tests the unsaved values of a section", async () => {
    const root = page();
    const answers = [data().test_fail, TEST_OK];
    const fetchFn = fakeFetch({ [SETTINGS_URL]: data().settings, [TEST_URL]: () => jsonResponse(answers.shift()) });
    const state = await mount(root, deps(fetchFn));
    type(control(root, "config_db_timeout"), "0.2");
    type(control(root, "mqtt_topics"), "a/#");
    const db = section(root, "config_db");
    db.querySelector(".admin-test").click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), { target: "config_db", overrides: { config_db_timeout: 0.2 } });
    assert.ok(db.querySelector(".admin-result--error"));
    assert.equal(db.querySelector(".admin-test").textContent, "Test connection");
    const result = await state.test(state.sections[0]);
    assert.deepEqual(result, TEST_OK);
    assert.equal(db.querySelector(".admin-result").textContent, "Connected to MongoDB 7.0.14 · 12 ms");
  });

  it("shows the errors of a connection test", async () => {
    const root = page();
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: data().settings,
      [TEST_URL]: () => jsonResponse({ error: "Some settings are invalid.", details: { mqtt_topics: ["Bad filter."] } }, 422),
    });
    const state = await mount(root, deps(fetchFn));
    assert.equal(await state.test(state.sections[1]), null);
    assert.equal(errorOf(root, "mqtt_topics").textContent, "Bad filter.");
    assert.equal(section(root, "mqtt").querySelector(".admin-result"), null);
  });

  it("mounts automatically only when the element is present", async () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    document.body.replaceChildren();
    assert.equal(autoMount(undefined), null);
    const original = globalThis.fetch;
    globalThis.fetch = fakeFetch({ [SETTINGS_URL]: data().settings_initial });
    try {
      const root = page();
      const state = await autoMount(document);
      assert.equal(state.body.updated_at, null);
      assert.equal(document.getElementById("live-line").textContent, "Live");
    } finally {
      globalThis.fetch = original;
    }
  });
  describe("live line", () => {
    const BOB = { updated_at: "2026-12-07T09:30:00+00:00", updated_by: "bob" };

    async function live({ line = null, routes = {} } = {}) {
      const root = page(line);
      const socket = new FakeLiveSocket();
      const fetchFn = fakeFetch({ [SETTINGS_URL]: data().settings, ...routes });
      const win = fakeWindow();
      const state = await mount(root, deps(fetchFn, { socket, window: win }));
      return { root, socket, fetchFn, win, state, el: document.getElementById("live-line") };
    }

    it("keeps the line the server rendered and follows the connection", async () => {
      const line = { class: "live-line status-dot status-dot--ok", "data-last-at": "2027-01-01T08:00:00Z", "data-last-user": "carol" };
      const { socket, win, el } = await live({ line });
      assert.equal(document.querySelectorAll("#live-line").length, 1);
      // The server knew a newer change than the loaded settings
      assert.equal(el.textContent, `Live · last change ${formatDateTime("2027-01-01T08:00:00Z")} by carol`);
      assert.deepEqual(socket.streams, ["settings"]);
      socket.setState("lost");
      assert.equal(el.textContent, "Live updates unavailable");
      assert.equal(el.title, LOST_REASON);
      assert.equal(el.className, "live-line status-dot status-dot--error");
      socket.setState("open");
      assert.equal(el.className, "live-line status-dot status-dot--ok");
      // Leaving the page closes the socket: that is no lost connection
      win.handlers.filter(([name]) => name === "beforeunload").at(-1)[1]();
      socket.setState("lost");
      assert.equal(el.className, "live-line status-dot status-dot--ok");
      socket.setState("expired");
      assert.equal(el.className, "live-line status-dot status-dot--error");
    });

    it("reloads the form when another admin saves", async () => {
      const saved = { ...data().settings, ...BOB };
      let body = data().settings;
      const { root, socket, fetchFn, state, el } = await live({ routes: { [SETTINGS_URL]: () => jsonResponse(body) } });
      const gets = () => fetchFn.calls.filter((call) => call.url === SETTINGS_URL).length;
      // The state at subscribe time, and the change saved by this page
      await socket.update("settings", { updated_at: state.body.updated_at, updated_by: "pbaus" });
      await socket.update("settings", { updated_at: null, updated_by: null });
      assert.equal(gets(), 1);
      body = saved;
      await socket.update("settings", BOB);
      assert.equal(gets(), 2);
      assert.equal(state.body.updated_by, "bob");
      assert.equal(el.textContent, `Live · last change ${formatDateTime(BOB.updated_at)} by bob`);
      assert.equal(root.querySelector(".alert--error").hidden, true);
    });

    it("keeps unsaved changes and says who changed the settings meanwhile", async () => {
      const { root, socket, fetchFn, state, el } = await live();
      type(control(root, "config_db_timeout"), "5");
      await socket.update("settings", BOB);
      assert.equal(fetchFn.calls.length, 1);
      assert.equal(state.hasChanges(), true);
      assert.equal(state.status.textContent, changedMeanwhile(BOB));
      assert.match(el.textContent, / by bob$/);
    });

    it("shows when the reload fails", async () => {
      let fail = false;
      const { root, socket } = await live({ routes: { [SETTINGS_URL]: () => (fail ? jsonResponse({ error: "Down" }, 503) : jsonResponse(data().settings)) } });
      fail = true;
      await socket.update("settings", BOB);
      await tick();
      assert.equal(root.querySelector(".alert--error").hidden, false);
    });
  });
});
