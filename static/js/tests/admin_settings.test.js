import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { LIVE_HINT, SOMEONE, autoMount, isNewer, mergeableValues, mount } from "../pages/admin_settings.js";
import { formatDateTime } from "../lib/format.js";
import { LOST_REASON } from "../lib/live_line.js";
import { PASSWORD_EMPTY, PASSWORD_TEXT, PASSWORD_TITLE, passwordDialog } from "../lib/password_dialog.js";
import { changedValues } from "../admin/fields.js";
import { ADMIN_ID, SETTINGS_URL, TEST_OK, TEST_URL, data } from "./admin_fixtures.js";

const TEST_EMAIL_URL = "/api/service/settings/test-email/";

/** A field of the group of the SMTP server, like GET settings/ describes it. */
function emailField(name, label, value = null) {
  return {
    name,
    group: "email",
    group_label: "Email (SMTP)",
    label,
    help: null,
    type: "string",
    min: null,
    max: null,
    step: null,
    choices: null,
    value,
    default: null,
    is_secret: false,
    is_set: value !== null,
    source: value === null ? "default" : "ui",
    locked: false,
    overridden_by: null,
    env_var: name.toUpperCase(),
  };
}
import {
  csrfDocument,
  FakeLiveSocket,
  click,
  fakeFetch,
  fakeLocation,
  fakeWindow,
  jsonResponse,
  tick,
  type,
} from "./helpers.js";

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
  Object.assign(root.dataset, {
    settingsUrl: SETTINGS_URL,
    testUrl: TEST_URL,
    testEmailUrl: TEST_EMAIL_URL,
    settingsPageUrl: "/admin/settings/",
    usersPageUrl: "/admin/users/",
    userCount: "4",
    currentUserId: ADMIN_ID,
  });
  document.body.append(root);
  return root;
}

const deps = (fetchFn, extra = {}) => ({
  fetchFn,
  location: fakeLocation("/admin/settings/"),
  document: csrfDocument("t"),
  window: fakeWindow(),
  ...extra,
});
const control = (root, name) => root.querySelector(`[data-field="${name}"] .input`);
const errorOf = (root, name) => root.querySelector(`[data-field="${name}"] .field__error`);
const section = (root, group) => root.querySelector(`[data-group="${group}"]`);
const changedValuesOf = (state) => changedValues(state.sections.flatMap((item) => item.controls));

describe("admin settings page", () => {
  it("merges the values of the editable fields", () => {
    // Passwords and locked fields are not merged
    const values = mergeableValues(data().settings.fields);
    assert.equal(values.config_db_timeout, "2");
    assert.equal(values.mqtt_username, "");
    assert.equal("config_db_password" in values || "mqtt_password" in values || "mqtt_hosts" in values, false);
  });

  it("compares the times of changes", () => {
    assert.equal(isNewer("2026-12-07T10:00:00+00:00", "2026-12-07T09:00:00Z"), true);
    assert.equal(isNewer("2026-12-07T09:00:00Z", "2026-12-07T10:00:00+01:00"), false);
    assert.equal(isNewer("2026-12-07T09:00:00Z", "2026-12-07T09:00:00+00:00"), false);
    assert.equal(isNewer("2026-12-07T09:00:00Z", null), true);
    assert.equal(isNewer(null, null), false);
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
    assert.match(live.textContent, /^Live · last change \d{4}-\d\d-\d\d \d\d:\d\d by alice$/);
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
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: (url, init) => jsonResponse(init.method === "PATCH" ? saved : data().settings),
    });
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
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: (url, init) =>
        init.method === "PATCH" ? jsonResponse(body, 422) : jsonResponse(data().settings),
    });
    const state = await mount(root, deps(fetchFn));
    type(control(root, "config_db_host"), "nope");
    assert.equal(await state.save(), null);
    assert.equal(
      errorOf(root, "config_db_host").textContent,
      "Must be a MongoDB connection string starting with mongodb:// or mongodb+srv://.",
    );
    assert.equal(errorOf(root, "realtime_history_size").hidden, false);
    assert.equal(state.alert.hidden, false);
    assert.equal(state.alert.textContent, "Some settings are invalid. nope: Unknown setting.");
    // A 422 without details only shows the message
    const second = await mount(
      page(),
      deps(
        fakeFetch({
          [SETTINGS_URL]: (url, init) =>
            init.method === "PATCH" ? jsonResponse({ error: "Invalid." }, 422) : jsonResponse(data().settings),
        }),
      ),
    );
    type(control(document.body, "config_db_host"), "x");
    await second.save();
    assert.equal(second.alert.textContent, "Invalid.");
  });

  it("keeps the masked password of the host and locks the credentials while typing", async () => {
    const root = page();
    const initial = data().settings_host_credentials;
    const invalid = data().host_credentials_422;
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: (url, init) => (init.method === "PATCH" ? jsonResponse(invalid, 422) : jsonResponse(initial)),
    });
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
    assert.deepEqual(JSON.parse(patch.init.body), {
      config_db_host: "mongodb://admin:********@db.example.com:27017/sensor_config",
    });
    assert.match(errorOf(root, "config_db_host").textContent, /only kept if nothing else/);
  });

  it("shows 409 and other errors in the alert", async () => {
    const root = page();
    const conflict = data().settings_409;
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: (url, init) =>
        init.method === "PATCH" ? jsonResponse(conflict.body, conflict.status) : jsonResponse(data().settings),
    });
    const state = await mount(root, deps(fetchFn));
    type(control(root, "config_db_name"), "other");
    await state.save();
    assert.match(state.alert.textContent, /set by environment variables and cannot be changed here: mqtt_hosts/);
    assert.equal(state.status.textContent, "");
  });

  it("redirects to the login page when the session expired", async () => {
    const root = page();
    const location = fakeLocation("/admin/settings/");
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: (url, init) =>
        init.method === "PATCH"
          ? jsonResponse({ error: "Authentication required." }, 401)
          : jsonResponse(data().settings),
    });
    const state = await mount(root, deps(fetchFn, { location }));
    type(control(root, "config_db_name"), "other");
    await state.save();
    assert.equal(location.assigned.length, 1);
    assert.equal(state.alert.hidden, true);
    const failed = await mount(
      page(),
      deps(async () => jsonResponse({ error: "Authentication required." }, 401), { location }),
    );
    assert.equal(failed, null);
    assert.equal(location.assigned.length, 2);
  });

  it("shows loading errors", async () => {
    const root = page();
    assert.equal(
      await mount(
        root,
        deps(async () => jsonResponse({ error: "Only administrators may use the admin settings." }, 403)),
      ),
      null,
    );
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
    assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), {
      target: "config_db",
      overrides: { config_db_timeout: 0.2 },
    });
    assert.ok(db.querySelector(".admin-result--error"));
    assert.equal(db.querySelector(".admin-test").textContent, "Test connection");
    const result = await state.test(state.sections[0]);
    assert.deepEqual(result, TEST_OK);
    assert.equal(db.querySelector(".admin-result").textContent, "Connected to MongoDB 7.0.14 · 12 ms");
  });

  it("sends a test email with the unsaved values of the SMTP server", async () => {
    const root = page();
    const settings = data().settings;
    settings.fields.push(
      emailField("email_host", "SMTP server", "smtp+tls://smtp.example.com"),
      emailField("email_from", "Sender"),
    );
    let release;
    const sent = { ok: true, message: "Sent a test email to admin@example.com.", latency_ms: 840 };
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: settings,
      [TEST_EMAIL_URL]: () => new Promise((resolve) => (release = () => resolve(jsonResponse(sent)))),
      [TEST_URL]: TEST_OK,
    });
    await mount(root, deps(fetchFn));
    const email = section(root, "email");
    assert.equal(email.querySelector(".admin-section__head h2").textContent, "EmailSMTP server");
    type(control(root, "email_from"), "kraken@example.com");
    email.querySelector(".admin-test-email").click();
    // Both buttons wait; the one clicked tells what is going on
    assert.equal(email.querySelector(".admin-test-email").textContent, "Sending …");
    assert.equal(email.querySelector(".admin-test").textContent, "Test connection");
    assert.ok(email.querySelector(".admin-test").disabled);
    assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), { overrides: { email_from: "kraken@example.com" } });
    release();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(email.querySelector(".admin-result").textContent, "Sent a test email to admin@example.com · 840 ms");
    assert.equal(email.querySelector(".admin-test-email").textContent, "Send test email");
    assert.equal(email.querySelector(".admin-test-email").disabled, false);
    // The connection test of the section names its target as usual
    email.querySelector(".admin-test").click();
    assert.equal(email.querySelector(".admin-test").textContent, "Testing …");
    assert.equal(email.querySelector(".admin-test-email").textContent, "Send test email");
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(JSON.parse(fetchFn.calls.at(-1).init.body).target, "email");
    // Other sections have no test email
    assert.equal(section(root, "config_db").querySelector(".admin-test-email"), null);
  });

  it("shows the errors of a connection test", async () => {
    const root = page();
    const fetchFn = fakeFetch({
      [SETTINGS_URL]: data().settings,
      [TEST_URL]: () =>
        jsonResponse({ error: "Some settings are invalid.", details: { mqtt_topics: ["Bad filter."] } }, 422),
    });
    const state = await mount(root, deps(fetchFn));
    assert.equal(await state.test(state.sections[1]), null);
    assert.equal(errorOf(root, "mqtt_topics").textContent, "Bad filter.");
    assert.equal(section(root, "mqtt").querySelector(".admin-result"), null);
  });

  describe("password of another server", () => {
    /**
     * The settings with the servers of the passwords (`sent_to`): CONFIG_DATABASE_PASSWORD is set in the environment,
     * the password of the SMTP server stored on the page.
     */
    function withPasswords(revision = data().settings.revision) {
      const settings = { ...data().settings, revision };
      settings.fields.find((field) => field.name === "config_db_password").sent_to = ["config_db_host"];
      settings.fields.push(emailField("email_host", "SMTP server", "smtp.example.com"), {
        ...emailField("email_password", "Password"),
        is_secret: true,
        is_set: true,
        source: "ui",
        sent_to: ["email_host"],
      });
      return settings;
    }
    const WRONG = {
      error: "Some settings are invalid.",
      details: { config_db_password: ["The password does not match the one set in CONFIG_DATABASE_PASSWORD."] },
    };
    const submit = (dialog, password) => {
      dialog.input.value = password;
      return dialog.confirm(new Event("submit"));
    };
    const isOpen = (dialog) => dialog.el.hasAttribute("open");
    const label = (dialog) => dialog.el.querySelector("label").textContent;

    /** The page with PATCH answered by `answers` in turn (a response or a function of the body). */
    async function settingsPage(answers = []) {
      const root = page();
      const patches = [];
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => {
          if (init?.method !== "PATCH") {
            return jsonResponse(withPasswords());
          }
          patches.push(JSON.parse(init.body));
          const answer = answers.shift() ?? jsonResponse(withPasswords());
          return typeof answer === "function" ? answer() : answer;
        },
        [TEST_URL]: TEST_OK,
        [TEST_EMAIL_URL]: TEST_OK,
      });
      const state = await mount(root, deps(fetchFn));
      return { root, state, patches, fetchFn, dialog: state.passwordDialog };
    }

    it("asks for a stored password before it is saved for another server", async () => {
      const { root, state, patches, dialog } = await settingsPage();
      // Without a change of its server, nothing is asked
      type(control(root, "config_db_name"), "other");
      assert.ok(await state.save());
      assert.equal(isOpen(dialog), false);
      assert.deepEqual(patches, [{ config_db_name: "other" }]);
      type(control(root, "email_host"), "smtp.other.com");
      assert.equal(await state.save(), null);
      assert.equal(patches.length, 1);
      assert.ok(isOpen(dialog));
      assert.equal(dialog.el.querySelector("h2").textContent, PASSWORD_TITLE);
      assert.equal(dialog.el.querySelector("p").textContent, PASSWORD_TEXT);
      assert.equal(label(dialog), "SMTP server password");
      assert.equal(await submit(dialog, ""), null);
      assert.equal(dialog.error.textContent, PASSWORD_EMPTY);
      assert.equal(patches.length, 1);
      const saved = await submit(dialog, "smtp-pw");
      // Sent to be compared, not as a new password
      assert.deepEqual(patches.at(-1), {
        email_host: "smtp.other.com",
        confirm_passwords: { email_password: "smtp-pw" },
      });
      assert.equal(saved.revision, data().settings.revision);
      assert.equal(isOpen(dialog), false);
      assert.equal(dialog.input.value, "");
      assert.equal(state.status.textContent, "Saved");
      // A new password typed on the page is sent as it is, without the dialog
      type(control(root, "email_host"), "smtp.third.com");
      type(root.querySelector("[data-field=email_password] input"), "typed");
      click(state.saveButton);
      await tick();
      assert.equal(isOpen(dialog), false);
      assert.deepEqual(patches.at(-1), { email_host: "smtp.third.com", email_password: "typed" });
    });

    it("asks for several passwords in turn, and keeps the dialog open for a refused one", async () => {
      const otherError = { error: "Some settings are invalid.", details: { config_db_host: ["Bad host."] } };
      const { root, state, patches, dialog } = await settingsPage([
        jsonResponse(WRONG, 422),
        jsonResponse(otherError, 422),
      ]);
      type(control(root, "config_db_host"), "mongodb://other:27017");
      type(control(root, "email_host"), "smtp.other.com");
      click(state.saveButton);
      assert.ok(isOpen(dialog));
      // Each with the title of its section
      assert.equal(label(dialog), "Kraken config DB password");
      assert.equal(await submit(dialog, "wrong"), null);
      assert.ok(isOpen(dialog));
      assert.equal(label(dialog), "SMTP server password");
      assert.equal(dialog.input.value, "");
      assert.deepEqual(patches, []);
      assert.equal(await submit(dialog, "smtp-pw"), null);
      assert.deepEqual(patches, [
        {
          config_db_host: "mongodb://other:27017",
          email_host: "smtp.other.com",
          confirm_passwords: { config_db_password: "wrong", email_password: "smtp-pw" },
        },
      ]);
      // The refused one is asked again, in the dialog; the page shows nothing
      assert.ok(isOpen(dialog));
      assert.equal(label(dialog), "Kraken config DB password");
      assert.equal(dialog.error.textContent, WRONG.details.config_db_password[0]);
      assert.equal(errorOf(root, "config_db_password").hidden, true);
      assert.equal(state.alert.hidden, true);
      // Another error closes the dialog and is shown on the page
      assert.equal(await submit(dialog, "env-pw"), null);
      assert.deepEqual(patches[1].confirm_passwords, { config_db_password: "env-pw", email_password: "smtp-pw" });
      assert.equal(isOpen(dialog), false);
      assert.equal(errorOf(root, "config_db_host").textContent, "Bad host.");
      assert.equal(state.alert.hidden, false);
      // The passwords are not kept: they are asked for again
      click(state.saveButton);
      assert.equal(label(dialog), "Kraken config DB password");
      assert.equal(dialog.input.value, "");
      click(dialog.cancelButton);
      assert.equal(isOpen(dialog), false);
      assert.equal(patches.length, 2);
      assert.equal(control(root, "config_db_host").value, "mongodb://other:27017"); // The edits stay
    });

    it("closes in a browser with Esc or the cross, and is busy while it saves", async () => {
      let finish;
      const { root, state, patches, dialog } = await settingsPage([
        () => new Promise((resolve) => (finish = () => resolve(jsonResponse(withPasswords())))),
      ]);
      // A browser's modal dialog: Esc closes it, which fires "close"
      let modal = 0;
      dialog.el.showModal = () => {
        modal += 1;
        dialog.el.setAttribute("open", "");
      };
      dialog.el.close = () => {
        dialog.el.removeAttribute("open");
        dialog.el.dispatchEvent(new Event("close"));
      };
      type(control(root, "email_host"), "smtp.other.com");
      await state.save();
      assert.equal(modal, 1);
      dialog.el.close(); // Esc
      await state.save();
      dialog.el.querySelector(".close-button").click();
      assert.equal(isOpen(dialog), false);
      await state.save();
      const sent = submit(dialog, "smtp-pw");
      assert.ok(dialog.confirmButton.classList.contains("button--busy"));
      assert.equal(await dialog.confirm(new Event("submit")), null);
      await tick();
      finish();
      await sent;
      assert.equal(patches.length, 1);
      assert.equal(modal, 3);
      assert.equal(isOpen(dialog), false);
      assert.equal(state.status.textContent, "Saved");
    });

    it("saves again with the same passwords after another admin saved first (412)", async () => {
      const theirs = { ...withPasswords("2026-12-07T09:30:00+00:00"), updated_by: "bob" };
      theirs.fields.find((field) => field.name === "config_db_name").value = "other";
      const stale = { error: "The settings were changed by someone else.", details: theirs };
      const { root, state, patches, dialog } = await settingsPage([jsonResponse(stale, 412)]);
      type(control(root, "config_db_host"), "mongodb://other:27017");
      await state.save();
      const saved = await submit(dialog, "env-pw");
      // Not asked again for the second save
      const body = { config_db_host: "mongodb://other:27017", confirm_passwords: { config_db_password: "env-pw" } };
      assert.deepEqual(patches, [body, body]);
      assert.ok(saved.fields);
      assert.equal(isOpen(dialog), false);
      assert.equal(state.status.textContent, "Saved");
    });

    it("asks for the password of a section before its test", async () => {
      const { root, state, fetchFn, dialog } = await settingsPage();
      const db = section(root, "config_db");
      const email = section(root, "email");
      // Only the passwords of the section count
      type(control(root, "email_host"), "smtp.other.com");
      db.querySelector(".admin-test").click();
      assert.equal(isOpen(dialog), false);
      await tick();
      assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), { target: "config_db", overrides: {} });
      type(control(root, "config_db_host"), "mongodb://other:27017");
      assert.equal(await state.test(state.sections[0]), null);
      assert.equal(label(dialog), "Kraken config DB password");
      assert.equal(db.querySelector(".admin-test").disabled, false);
      assert.deepEqual(await submit(dialog, "env-pw"), TEST_OK);
      assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), {
        target: "config_db",
        overrides: { config_db_host: "mongodb://other:27017", confirm_passwords: { config_db_password: "env-pw" } },
      });
      assert.equal(isOpen(dialog), false);
      assert.equal(db.querySelector(".admin-result").textContent, "Connected to MongoDB 7.0.14 · 12 ms");
      // The test email, too
      email.querySelector(".admin-test-email").click();
      assert.ok(isOpen(dialog));
      await submit(dialog, "smtp-pw");
      assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), {
        overrides: { email_host: "smtp.other.com", confirm_passwords: { email_password: "smtp-pw" } },
      });
    });

    it("keeps a refused password of a test in the dialog, and shows other errors on the page", async () => {
      const root = page();
      const answers = [
        jsonResponse(WRONG, 422),
        jsonResponse({ error: "Some settings are invalid.", details: { config_db_host: ["Bad host."] } }, 422),
      ];
      const fetchFn = fakeFetch({ [SETTINGS_URL]: withPasswords(), [TEST_URL]: () => answers.shift() });
      const state = await mount(root, deps(fetchFn));
      const dialog = state.passwordDialog;
      type(control(root, "config_db_host"), "mongodb://other:27017");
      await state.test(state.sections[0]);
      assert.equal(await submit(dialog, "wrong"), null);
      assert.ok(isOpen(dialog));
      assert.equal(dialog.error.textContent, WRONG.details.config_db_password[0]);
      assert.equal(section(root, "config_db").querySelector(".admin-test").textContent, "Test connection");
      assert.equal(await submit(dialog, "env-pw"), null);
      assert.equal(isOpen(dialog), false);
      assert.equal(errorOf(root, "config_db_host").textContent, "Bad host.");
    });

    it("creates the dialog in the document by default", () => {
      const dialog = passwordDialog({ onConfirm: () => null });
      dialog.open();
      assert.equal(dialog.el.parentNode, document.body);
      // Enter in the field submits the form
      dialog.el.querySelector("form").dispatchEvent(new Event("submit", { cancelable: true }));
      assert.equal(dialog.error.textContent, PASSWORD_EMPTY);
      dialog.close();
      assert.equal(isOpen(dialog), false);
      dialog.el.remove();
    });
  });

  it("mounts automatically only when the element is present", async () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    document.body.replaceChildren();
    assert.equal(autoMount(undefined), null);
    const original = globalThis.fetch;
    globalThis.fetch = fakeFetch({ [SETTINGS_URL]: data().settings_initial });
    try {
      page();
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
      const line = {
        class: "live-line status-dot status-dot--ok",
        "data-last-at": "2027-01-01T08:00:00Z",
        "data-last-user": "carol",
      };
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
      win.handlers
        .filter(([name]) => name === "beforeunload")
        .at(-1)[1]();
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
      await socket.update("settings", { updated_at: state.body.updated_at, updated_by: "alice" });
      await socket.update("settings", { updated_at: null, updated_by: null });
      assert.equal(gets(), 1);
      body = saved;
      await socket.update("settings", BOB);
      assert.equal(gets(), 2);
      assert.equal(state.body.updated_by, "bob");
      assert.equal(el.textContent, `Live · last change ${formatDateTime(BOB.updated_at)} by bob`);
      assert.equal(root.querySelector(".alert--error").hidden, true);
    });

    /** The settings saved by bob: `values` replace those of the fixture. */
    const saved = (values, change = BOB) => ({
      ...data().settings,
      ...change,
      fields: data().settings.fields.map((field) =>
        field.name in values ? { ...field, value: values[field.name], source: "ui" } : field,
      ),
    });
    const tags = (root) =>
      [...root.querySelectorAll(".admin-updated-tag")].map((tag) => [
        tag.closest("[data-field]").dataset.field,
        tag.textContent,
      ]);

    it("merges the settings of another admin into the edits, with conflicts", async () => {
      let body = data().settings;
      const { root, socket, state, el } = await live({ routes: { [SETTINGS_URL]: () => jsonResponse(body) } });
      type(control(root, "config_db_timeout"), "5"); // bob changes it, too: conflict
      type(control(root, "session_days"), "30"); // only mine
      type(control(root, "realtime_history_size"), "6000"); // bob sets the same
      const password = control(root, "mqtt_password");
      type(password, "secret"); // a password is kept, as it cannot be compared
      body = saved({ config_db_timeout: 3, realtime_history_size: 6000, config_db_name: "other" });
      await socket.update("settings", BOB);
      assert.match(el.textContent, / by bob$/);
      assert.equal(control(root, "config_db_name").value, "other");
      assert.deepEqual(tags(root), [["config_db_name", "updated by bob"]]);
      assert.ok(control(root, "config_db_name").closest(".admin-updated"));
      assert.equal(control(root, "session_days").value, "30");
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.equal(control(root, "realtime_history_size").value, "6000");
      assert.equal(control(root, "mqtt_password").value, "secret");
      assert.deepEqual(Object.keys(state.hasChanges() && changedValuesOf(state)), [
        "config_db_timeout",
        "mqtt_password",
        "session_days",
      ]);
      // The conflict: bob's value, and Save is blocked until it is resolved
      const box = section(root, "config_db").querySelector('[data-field="config_db_timeout"] .admin-theirs');
      assert.equal(box.querySelector(".admin-theirs__who").textContent, "bob set");
      assert.equal(box.querySelector(".admin-theirs__value").textContent, "3");
      assert.equal(state.saveButton.disabled, true);
      assert.equal(state.status.textContent, "Resolve 1 conflict to save");
      assert.equal(state.status.className, "admin-status admin-status--warning");
      const banner = root.querySelector(".admin-banner");
      assert.equal(banner.hidden, false);
      assert.match(
        banner.textContent,
        new RegExp(
          "^bob changed the settings at \\d\\d:\\d\\d:\\d\\d while you were editing\\. " +
            "1 field you changed was also changed by bob\\. Pick a value for each before saving\\. " +
            "1 field you did not touch was updated to the new value\\.",
        ),
      );
      assert.equal(root.querySelector(".admin-dismiss").hidden, true);
      root.querySelector(".admin-review").dispatchEvent(new Event("click"));
      assert.equal(document.activeElement, control(root, "config_db_timeout"));
      click(box.querySelector(".admin-use-theirs"));
      assert.equal(control(root, "config_db_timeout").value, "3");
      assert.equal(root.querySelector(".admin-theirs"), null);
      assert.equal(state.saveButton.disabled, false);
      assert.equal(state.status.textContent, "");
      assert.equal(banner.hidden, true);
      // The mark of the taken field stays until the field is edited
      assert.deepEqual(tags(root), [["config_db_name", "updated by bob"]]);
      type(control(root, "config_db_name"), "mine");
      assert.deepEqual(tags(root), []);
      assert.equal(control(root, "config_db_name").closest(".admin-updated"), null);
    });

    it("keeps the banner without conflicts until it is dismissed", async () => {
      let body = data().settings;
      const { root, socket } = await live({ routes: { [SETTINGS_URL]: () => jsonResponse(body) } });
      type(control(root, "config_db_timeout"), "5");
      body = saved({ log_level: "ERROR" }, BOB);
      await socket.update("settings", BOB);
      const banner = root.querySelector(".admin-banner");
      assert.equal(banner.hidden, false);
      assert.equal(root.querySelector(".admin-review").hidden, true);
      click(root.querySelector(".admin-dismiss"));
      assert.equal(banner.hidden, true);
      assert.equal(control(root, "config_db_timeout").value, "5");
    });

    it("keeps mine on request, keeps open conflicts, and discards mine", async () => {
      let body = data().settings;
      const { root, socket, state } = await live({ routes: { [SETTINGS_URL]: () => jsonResponse(body) } });
      type(control(root, "config_db_timeout"), "5");
      type(control(root, "log_level"), "DEBUG");
      body = saved(
        { config_db_timeout: 3, log_level: "ERROR" },
        { updated_at: "2026-12-07T09:00:00+00:00", updated_by: null },
      );
      await socket.update("settings", { updated_at: body.updated_at });
      assert.equal(root.querySelectorAll(".admin-theirs").length, 2);
      assert.equal(root.querySelector(".admin-theirs__who").textContent, `${SOMEONE} set`);
      // A later change of another field: the open conflicts stay
      body = saved({ config_db_timeout: 3, log_level: "ERROR", mqtt_username: "carol" }, BOB);
      await socket.update("settings", BOB);
      assert.equal(root.querySelectorAll(".admin-theirs").length, 2);
      assert.deepEqual(tags(root), [["mqtt_username", "updated by bob"]]);
      click(root.querySelector('[data-field="config_db_timeout"] .admin-keep-mine'));
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.equal(state.status.textContent, "Resolve 1 conflict to save");
      assert.equal(root.querySelector(".admin-banner").hidden, false);
      click(root.querySelector(".admin-discard"));
      assert.equal(control(root, "config_db_timeout").value, "3");
      assert.equal(control(root, "log_level").value, "ERROR");
      assert.equal(state.hasChanges(), false);
      assert.equal(root.querySelector(".admin-banner").hidden, true);
      assert.equal(state.saveButton.disabled, false);
    });

    it("takes the settings of another admin without edits, and shows a cleared value", async () => {
      let body = data().settings;
      const { root, socket, state } = await live({ routes: { [SETTINGS_URL]: () => jsonResponse(body) } });
      body = saved({ config_db_name: "other" });
      await socket.update("settings", BOB);
      assert.equal(control(root, "config_db_name").value, "other");
      assert.equal(state.status.textContent, "");
      assert.equal(state.status.className, "admin-status");
      assert.equal(root.querySelector(".admin-banner").hidden, true);
      // A conflict with a value cleared by the other admin, and an update that brings nothing new
      type(control(root, "config_db_username"), "me");
      body = saved(
        { config_db_name: "other", config_db_username: null },
        { updated_at: "2026-12-07T10:00:00+00:00", updated_by: "bob" },
      );
      await socket.update("settings", { updated_at: body.updated_at });
      assert.equal(root.querySelector(".admin-theirs__value").textContent, "none (the default)");
      await socket.update("settings", { updated_at: "2026-12-07T11:00:00+00:00" });
      assert.equal(root.querySelectorAll(".admin-theirs").length, 1);
    });

    it("ignores changes while saving, and saves the merged values", async () => {
      let body = data().settings;
      const patches = [];
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => {
          if (init?.method === "PATCH") {
            patches.push(JSON.parse(init.body));
            return jsonResponse(
              saved({ config_db_timeout: 5 }, { updated_at: "2026-12-07T12:00:00+00:00", updated_by: "alice" }),
            );
          }
          return jsonResponse(body);
        },
      });
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      type(control(root, "config_db_timeout"), "5");
      const saving = state.save();
      assert.equal(state.saveButton.disabled, true);
      await socket.update("settings", BOB);
      await saving;
      assert.deepEqual(patches, [{ config_db_timeout: 5 }]);
      assert.equal(fetchFn.calls.filter((call) => !call.init?.method).length, 1);
      assert.equal(state.status.textContent, "Saved");
    });

    it("merges the settings of an admin who saved first (412), and saves again", async () => {
      const theirs = { ...saved({ config_db_name: "other" }), revision: BOB.updated_at };
      const patches = [];
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => {
          if (init?.method !== "PATCH") {
            return jsonResponse(data().settings);
          }
          patches.push({ body: JSON.parse(init.body), revision: init.headers["If-Match"] });
          return patches.length === 1
            ? jsonResponse({ error: "The settings were changed by someone else.", details: theirs }, 412)
            : jsonResponse(saved({ config_db_name: "other", config_db_timeout: 5 }));
        },
      });
      const root = page();
      const state = await mount(root, deps(fetchFn));
      type(control(root, "config_db_timeout"), "5");
      const result = await state.save();
      assert.deepEqual(patches, [
        { body: { config_db_timeout: 5 }, revision: `"${data().settings.revision}"` },
        { body: { config_db_timeout: 5 }, revision: `"${BOB.updated_at}"` },
      ]);
      assert.equal(result.fields.find((field) => field.name === "config_db_name").value, "other");
      assert.equal(state.status.textContent, "Saved");
      assert.equal(root.querySelector(".alert--error")?.hidden ?? true, true);
    });

    it("stops at the conflicts with an admin who saved first (412)", async () => {
      const theirs = { ...saved({ config_db_timeout: 3 }), revision: BOB.updated_at };
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) =>
          init?.method === "PATCH"
            ? jsonResponse({ error: "The settings were changed by someone else.", details: theirs }, 412)
            : jsonResponse(data().settings),
      });
      const root = page();
      const state = await mount(root, deps(fetchFn));
      type(control(root, "config_db_timeout"), "5");
      assert.equal(await state.save(), null);
      assert.equal(fetchFn.calls.filter((call) => call.init?.method === "PATCH").length, 1);
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.equal(root.querySelector(".admin-theirs__value").textContent, "3");
      assert.equal(state.status.textContent, "Resolve 1 conflict to save");
      assert.equal(state.body.revision, BOB.updated_at);
    });

    /** A promise with its `resolve`, to answer a request when the test says so. */
    const deferred = () => {
      let resolve;
      const promise = new Promise((done) => (resolve = done));
      return { promise, resolve };
    };
    const OWN = { updated_at: "2026-12-07T12:00:00+00:00", updated_by: "alice" };

    it("follows a change of another admin seen while a save failed (422)", async () => {
      let body = data().settings;
      const patch = deferred();
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => (init?.method === "PATCH" ? patch.promise : jsonResponse(body)),
      });
      const root = page({ class: "live-line status-dot status-dot--ok" });
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      const gets = () => fetchFn.calls.filter((call) => !call.init?.method).length;
      type(control(root, "config_db_timeout"), "5");
      const saving = state.save();
      // Bob saves while the PATCH is on its way, and the PATCH is refused by the validation
      body = saved({ config_db_name: "other" });
      await socket.update("settings", BOB);
      assert.equal(gets(), 1);
      patch.resolve(jsonResponse(data().settings_422.body, 422));
      assert.equal(await saving, null);
      await tick();
      assert.equal(gets(), 2);
      assert.equal(state.body.updated_by, "bob");
      assert.equal(control(root, "config_db_name").value, "other");
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.match(document.getElementById("live-line").textContent, / by bob$/);
      assert.equal(state.missed, null);
    });

    it("does not reload for the own save seen while saving, nor for a change older than the form", async () => {
      const patch = deferred();
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => (init?.method === "PATCH" ? patch.promise : jsonResponse(data().settings)),
      });
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      type(control(root, "config_db_timeout"), "5");
      const saving = state.save();
      await socket.update("settings", OWN);
      patch.resolve(jsonResponse(saved({ config_db_timeout: 5 }, OWN)));
      await saving;
      await socket.update("settings", BOB);
      await tick();
      assert.equal(fetchFn.calls.filter((call) => !call.init?.method).length, 1);
      assert.equal(state.body.updated_at, OWN.updated_at);
      assert.equal(state.status.textContent, "Saved");
    });

    it("follows a change seen while saving after merging a 412 with conflicts", async () => {
      const carol = { updated_at: "2026-12-07T13:00:00+00:00", updated_by: "carol" };
      let body = data().settings;
      const patch = deferred();
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => (init?.method === "PATCH" ? patch.promise : jsonResponse(body)),
      });
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      type(control(root, "config_db_timeout"), "5");
      const saving = state.save();
      body = saved({ config_db_timeout: 3, mqtt_username: "carol" }, carol);
      await socket.update("settings", carol);
      const theirs = saved({ config_db_timeout: 3 });
      patch.resolve(jsonResponse({ error: "The settings were changed by someone else.", details: theirs }, 412));
      assert.equal(await saving, null);
      await tick();
      assert.equal(state.body.updated_by, "carol");
      assert.equal(control(root, "mqtt_username").value, "carol");
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.equal(root.querySelector(".admin-theirs__value").textContent, "3");
    });

    it("ignores a reload that ends after a newer save", async () => {
      const get = deferred();
      let first = true;
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => {
          if (init?.method === "PATCH") {
            return jsonResponse(saved({ config_db_timeout: 5 }, OWN));
          }
          if (first) {
            first = false;
            return jsonResponse(data().settings);
          }
          return get.promise;
        },
      });
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      const following = socket.update("settings", BOB);
      type(control(root, "config_db_timeout"), "5");
      await state.save();
      assert.equal(state.body.updated_at, OWN.updated_at);
      // The reload of bob's change answers with his (older) settings
      get.resolve(jsonResponse(saved({ config_db_name: "other" })));
      await following;
      assert.equal(state.body.updated_at, OWN.updated_at);
      assert.equal(control(root, "config_db_timeout").value, "5");
      assert.notEqual(control(root, "config_db_name").value, "other");
      assert.equal(state.status.textContent, "Saved");
      assert.equal(root.querySelector(".admin-banner").hidden, true);
    });

    it("follows a reload that ends while saving once the save ended", async () => {
      const get = deferred();
      const patch = deferred();
      let body = data().settings;
      let gets = 0;
      const fetchFn = fakeFetch({
        [SETTINGS_URL]: (url, init) => {
          if (init?.method === "PATCH") {
            return patch.promise;
          }
          gets += 1;
          return gets === 2 ? get.promise : jsonResponse(body);
        },
      });
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(fetchFn, { socket }));
      const carol = { updated_at: "2026-12-07T13:00:00+00:00", updated_by: "carol" };
      const following = socket.update("settings", carol);
      type(control(root, "session_days"), "30");
      const saving = state.save();
      body = saved({ config_db_name: "other" }, carol);
      get.resolve(jsonResponse(body));
      await following;
      // Not merged into the form while the PATCH is on its way
      assert.equal(state.body.updated_at, data().settings.updated_at);
      assert.deepEqual(state.missed, carol);
      patch.resolve(jsonResponse(data().settings_422.body, 422));
      await saving;
      await tick();
      assert.equal(gets, 3);
      assert.equal(state.body.updated_by, "carol");
      assert.equal(control(root, "config_db_name").value, "other");
      assert.equal(control(root, "session_days").value, "30");
    });

    it("shows when the reload fails", async () => {
      let fail = false;
      const { root, socket } = await live({
        routes: { [SETTINGS_URL]: () => (fail ? jsonResponse({ error: "Down" }, 503) : jsonResponse(data().settings)) },
      });
      fail = true;
      await socket.update("settings", BOB);
      await tick();
      assert.equal(root.querySelector(".alert--error").hidden, false);
    });
  });
});
