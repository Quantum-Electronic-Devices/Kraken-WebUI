import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ApiError } from "../lib/api.js";
import { adminTabs, setAlert } from "../admin/common.js";
import {
  GROUPS,
  MASK,
  changedValues,
  fieldControl,
  hostCredentials,
  isHostField,
  isNumeric,
  linkHostCredentials,
  overrideNoteText,
  placeholderOf,
  parseValue,
  passwordsToEnter,
  postgresUrlParts,
  sectionsOf,
  smtpCredentials,
  sourceLegend,
  sourceTag,
  stepWhole,
} from "../admin/fields.js";
import { buildSection, startupEntries, startupLabel, startupPanel, testResult } from "../admin/sections.js";
import {
  OWN_ROLE_LOCKED,
  PASSWORD_HINT,
  activeAdmins,
  canChangeOwnRole,
  changedDetails,
  createPanel,
  detailRow,
  editForm,
  formField,
  fullName,
  PASSWORD_PENDING,
  PASSWORD_PENDING_HINT,
  passwordForm,
  roleCards,
  roleLabel,
  roleTag,
  showFieldErrors,
  singleAdminNotice,
  splitName,
  userRow,
} from "../admin/users.js";
import { ADMIN_ID, TEST_OK, data, fieldOf } from "./admin_fixtures.js";
import { click, tick, type } from "./helpers.js";

const settings = () => data().settings;
const field = (name) => fieldOf(settings(), name);
const key = (el, name) => {
  const event = new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true });
  el.dispatchEvent(event);
  return event;
};

describe("admin common", () => {
  it("sets alerts", () => {
    const el = document.createElement("div");
    setAlert(el, "Bad");
    assert.equal(el.hidden, false);
    assert.equal(el.textContent, "Bad");
    setAlert(el, null);
    assert.equal(el.hidden, true);
    assert.equal(el.childNodes.length, 0);
  });

  it("renders the tab row with the user count", () => {
    const tabs = adminTabs({ active: "users", settingsUrl: "/s/", backupUrl: "/b/", usersUrl: "/u/", userCount: 4 });
    const [settingsTab, backupTab, usersTab] = tabs.el.querySelectorAll(".tabs__tab");
    assert.equal(settingsTab.getAttribute("href"), "/s/");
    assert.equal(backupTab.getAttribute("href"), "/b/");
    assert.equal(backupTab.hasAttribute("aria-current"), false);
    assert.equal(settingsTab.hasAttribute("aria-current"), false);
    assert.equal(usersTab.getAttribute("aria-current"), "page");
    assert.equal(usersTab.textContent, "Users and roles 4");
    assert.ok(usersTab.querySelector(".count--current"));
    tabs.setCount(5);
    assert.equal(usersTab.querySelector(".count").textContent, "5");
    assert.ok(tabs.el.contains(tabs.actions));
    const other = adminTabs({ active: "settings", settingsUrl: "/s/", usersUrl: "/u/", userCount: "2" });
    assert.equal(other.el.querySelector(".tabs__tab").getAttribute("aria-current"), "page");
    assert.equal(other.el.querySelector(".count--current"), null);
  });
});

describe("admin settings fields", () => {
  it("renders the source tags and the legend", () => {
    assert.ok(sourceTag("environment").querySelector(".icon--lock"));
    assert.equal(sourceTag("environment").textContent, "environment");
    assert.equal(sourceTag("ui").textContent, "set here");
    assert.match(sourceTag("ui").className, /source-tag--ui/);
    assert.equal(sourceTag("default").textContent, "default");
    assert.equal(sourceTag("other").textContent, "other");
    assert.match(sourceTag("other").className, /source-tag--default/);
    assert.equal(sourceLegend().querySelectorAll(".source-tag").length, 3);
  });

  it("groups the fields by their group, keeping unknown groups", () => {
    const fields = [
      ...settings().fields,
      { ...field("mqtt_username"), name: "x", group: "extra", group_label: "Extra things" },
      { ...field("mqtt_username"), name: "y", group: "bare", group_label: undefined },
    ];
    const sections = sectionsOf(fields);
    assert.deepEqual(
      sections.map((section) => [section.group, section.title, section.testable, section.fields.length]),
      [
        ["config_db", "Kraken config", true, 5],
        ["mqtt", "MQTT broker", true, 5],
        ["web", "Web interface", false, 2],
        ["extra", "Extra things", false, 1],
        ["bare", "bare", false, 1],
      ],
    );
    assert.equal(sections[0].subtitle, GROUPS.config_db.subtitle);
    assert.equal(sections[3].subtitle, null);
  });

  it("detects numbers by type, or by value without a type", () => {
    assert.equal(isNumeric(field("config_db_timeout")), true);
    assert.equal(isNumeric(field("session_days")), true);
    assert.equal(isNumeric(field("log_level")), false);
    assert.equal(isNumeric({ value: 3 }), true);
    assert.equal(isNumeric({ value: null, default: 3 }), true);
    assert.equal(isNumeric({ value: "a", default: null }), false);
  });

  it("parses input text", () => {
    const timeout = field("config_db_timeout");
    assert.equal(parseValue(timeout, " 2.5 "), 2.5);
    assert.equal(parseValue(timeout, "abc"), "abc");
    assert.equal(parseValue(timeout, "  "), null);
    assert.equal(parseValue(field("mqtt_topics"), " a/# "), "a/#");
  });

  it("puts edits back into a new control, resets it and tags it as updated", () => {
    const name = fieldControl(field("config_db_name"));
    type(name.control, "other");
    const copy = fieldControl(field("config_db_name"));
    copy.restore(name.snapshot());
    assert.equal(copy.changed(), true);
    copy.reset();
    assert.equal(copy.control.value, "sensor_config");
    copy.markUpdated(null);
    assert.equal(copy.el.querySelector(".admin-updated-tag").textContent, "updated");
    assert.equal(copy.el.querySelector(".admin-updated-tag").previousElementSibling.tagName, "LABEL");
    // A password: typed, applied or cleared
    const password = fieldControl(field("mqtt_password"));
    for (const snapshot of [
      { typed: "typed", staged: undefined },
      { typed: "", staged: "applied" },
      { typed: "", staged: null },
    ]) {
      password.restore(snapshot);
      assert.deepEqual(password.snapshot(), snapshot);
      assert.equal(password.changed(), true);
    }
    assert.equal(
      password.el.querySelector(".admin-applied").textContent,
      "Password cleared. It is removed with Save changes.",
    );
    password.reset();
    assert.equal(password.changed(), false);
    assert.equal(password.el.querySelector(".admin-applied").hidden, true);
    const stored = fieldControl({ ...field("mqtt_password"), is_set: false });
    stored.restore({ typed: "", staged: null });
    stored.reset();
    assert.equal(stored.control.placeholder, "Not set");
    password.markUpdated("bob");
    assert.equal(password.el.querySelector(".admin-updated-tag").textContent, "updated by bob");
    // Typing a password is an edit: the mark goes
    type(password.control, "mine");
    assert.equal(password.el.querySelector(".admin-updated-tag"), null);
    assert.equal(password.el.classList.contains("admin-updated"), false);
  });

  it("renders a field set on the page and tracks changes", () => {
    const control = fieldControl(field("config_db_name"));
    assert.equal(control.control.value, "sensor_config");
    assert.equal(control.el.querySelector(".source-tag").textContent, "set here");
    assert.equal(control.el.querySelector("label").getAttribute("for"), "setting-config_db_name");
    assert.equal(control.changed(), false);
    assert.ok(control.control.classList.contains("input--mono"));
    type(control.control, "other");
    assert.ok(control.control.classList.contains("input--changed"));
    assert.equal(control.changed(), true);
    assert.equal(control.value(), "other");
    type(control.control, "");
    assert.equal(control.value(), null);
    control.showErrors(["Bad name.", "Really."]);
    const error = control.el.querySelector(".field__error");
    assert.equal(error.hidden, false);
    assert.equal(error.textContent, "Bad name. Really.");
    assert.equal(control.control.getAttribute("aria-invalid"), "true");
    control.showErrors([]);
    assert.equal(error.hidden, true);
    assert.equal(control.control.getAttribute("aria-invalid"), "false");
  });

  it("renders numbers with their bounds, defaults and hints", () => {
    const history = fieldControl(field("realtime_history_size"));
    assert.equal(history.control.type, "number");
    assert.equal(history.control.getAttribute("step"), "1");
    assert.equal(history.control.getAttribute("min"), "1");
    assert.equal(history.control.getAttribute("max"), "100000");
    assert.equal(history.el.querySelector(".field__hint").textContent, field("realtime_history_size").help);
    type(history.control, "200");
    assert.equal(history.value(), 200);
    const timeout = fieldControl(field("config_db_timeout"));
    assert.equal(timeout.control.getAttribute("step"), "any");
    assert.equal(timeout.control.placeholder, "2");
    const legacy = fieldControl({
      ...field("config_db_timeout"),
      type: undefined,
      min: undefined,
      max: undefined,
      step: undefined,
    });
    assert.equal(legacy.control.type, "number");
    assert.equal(legacy.control.hasAttribute("min"), false);
    const topics = fieldControl(field("mqtt_topics"));
    assert.equal(topics.control.type, "text");
    assert.equal(topics.control.hasAttribute("step"), false);
    assert.equal(topics.el.querySelector(".field__hint").textContent, "Comma-separated MQTT filters, + and # allowed.");
    const user = fieldControl(field("mqtt_username"));
    assert.equal(user.control.value, "");
    assert.equal(user.control.placeholder, "Not set");
    assert.equal(user.control.classList.contains("input--mono"), false);
    assert.equal(user.el.querySelector(".field__hint:not(.admin-override)"), null);
  });

  it("renders choices as a select", () => {
    const level = fieldControl(field("log_level"));
    assert.equal(level.control.tagName, "SELECT");
    assert.equal(level.control.value, "WARNING");
    assert.deepEqual(
      [...level.control.options].map((option) => option.value),
      ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
    );
    level.control.value = "DEBUG";
    level.control.dispatchEvent(new Event("change"));
    assert.ok(level.control.classList.contains("input--changed"));
    level.control.value = "WARNING";
    level.control.dispatchEvent(new Event("change"));
    assert.equal(level.control.classList.contains("input--changed"), false);
    level.control.value = "DEBUG";
    assert.equal(level.changed(), true);
    assert.equal(level.value(), "DEBUG");
  });

  it("locks fields set in the environment", () => {
    const hosts = fieldControl(field("mqtt_hosts"));
    assert.equal(hosts.control.disabled, true);
    assert.equal(hosts.control.value, "mosquitto:1883");
    assert.ok(hosts.el.querySelector(".icon--lock"));
    assert.equal(
      hosts.el.querySelector(".field__hint").textContent,
      "Set by MQTT_HOST. Remove the variable to manage it here.",
    );
    hosts.control.value = "changed";
    assert.equal(hosts.changed(), false);
  });

  it("stages a new password with the check button or Enter", () => {
    const control = fieldControl(field("mqtt_password"));
    const input = control.control;
    const apply = control.el.querySelector(".admin-secret__apply");
    const clearButton = control.el.querySelector(".admin-secret__clear");
    const note = control.el.querySelector(".admin-applied");
    assert.equal(input.type, "password");
    assert.equal(input.placeholder, "********");
    assert.equal(apply.hidden, true);
    assert.equal(clearButton.hidden, false);
    assert.equal(control.changed(), false);
    click(apply);
    assert.equal(note.hidden, true);
    type(input, "n");
    assert.equal(apply.hidden, false);
    assert.equal(control.changed(), true);
    assert.equal(control.value(), "n");
    type(input, "new-pw");
    click(apply);
    assert.equal(input.value, "");
    assert.equal(apply.hidden, true);
    assert.equal(note.hidden, false);
    assert.equal(note.textContent, "New password applied. It is stored with Save changes.");
    assert.equal(control.value(), "new-pw");
    type(input, "x");
    assert.equal(note.hidden, true);
    assert.equal(key(input, "a").defaultPrevented, false);
    assert.equal(key(input, "Enter").defaultPrevented, true);
    assert.equal(control.value(), "x");
    click(clearButton);
    assert.equal(control.value(), null);
    assert.equal(control.changed(), true);
    assert.equal(input.placeholder, "Not set");
    assert.equal(clearButton.hidden, true);
    assert.equal(note.textContent, "Password cleared. It is removed with Save changes.");
    control.showErrors(["Too long."]);
    assert.equal(input.getAttribute("aria-invalid"), "true");
  });

  it("hides Clear for unset passwords until one is applied", () => {
    const control = fieldControl({ ...field("mqtt_password"), source: "default", is_set: false });
    const clearButton = control.el.querySelector(".admin-secret__clear");
    assert.equal(control.control.placeholder, "Not set");
    assert.equal(clearButton.hidden, true);
    type(control.control, "pw");
    key(control.control, "Enter");
    assert.equal(clearButton.hidden, false);
    assert.equal(control.control.placeholder, "********");
  });

  it("locks passwords set in the environment", () => {
    const control = fieldControl(field("config_db_password"));
    const clearButton = control.el.querySelector(".admin-secret__clear");
    assert.equal(control.control.disabled, true);
    assert.equal(control.control.placeholder, "********");
    assert.equal(clearButton.disabled, true);
    assert.equal(clearButton.hidden, false);
    assert.equal(clearButton.getAttribute("aria-disabled"), "true");
    assert.equal(clearButton.title, "Set by CONFIG_DATABASE_PASSWORD, cannot be cleared here");
    assert.match(
      control.el.textContent,
      /Set by CONFIG_DATABASE_PASSWORD \(or its _FILE secret\)\. Remove the variable/,
    );
    assert.equal(control.changed(), false);
  });

  it("reads the credentials of a host like the server", () => {
    const cases = [
      ["mongodb://kraken:s%40cret@db:27017/sensors", { username: "kraken", hasPassword: true }],
      [" mongodb+srv://a%20b+c:********@cluster/x?tls=true ", { username: "a b+c", hasPassword: true }],
      ["mongodb://k@raken:p@ss/word@db/x", { username: "k@raken", hasPassword: true }],
      ["mongodb://u%:p?w@db", { username: "u%", hasPassword: true }],
      ["mongodb://user@db1,db2", { username: "user", hasPassword: false }],
      ["mongodb://user:@db", { username: "user", hasPassword: false }],
      ["mongodb://bad%E0%A4%A:pw@db", { username: "bad%E0%A4%A", hasPassword: true }],
      ["mongodb://db:27017/?appName=a@b", null],
      ["http://u:pw@db", null],
      ["", null],
      [null, null],
    ];
    for (const [host, expected] of cases) {
      assert.deepEqual(hostCredentials(host), expected, host);
    }
  });

  it("reads the parts of a PostgreSQL URL like the server", () => {
    const parts = (username, hasPassword, database) => ({ username, hasPassword, database });
    const cases = [
      ["postgres://kraken:s%40cret@db:5433/sensors?sslmode=require", parts("kraken", true, "sensors")],
      [" PostgreSQL://a%20b@db/my+db ", parts("a b", false, "my db")],
      ["psql://k@raken:p@ss/word@db/x", parts("k@raken", true, "x")],
      ["pgsql://:pw@db", parts(null, true, null)],
      ["postgis://db/", parts(null, false, null)],
      ["postgres://db?sslmode=require", parts(null, false, null)],
      ["postgres://db/a/b", parts(null, false, "a/b")],
      ["postgres://db/bad%E0%A4%A", parts(null, false, "bad%E0%A4%A")],
      ["postgres:////var/run/postgresql/sensors", parts(null, false, "sensors")],
      ["postgres://u:p@//var/run/postgresql/x?sslmode=disable", parts("u", true, "x")],
      ["postgres://%2Fvar%2Frun%2Fpostgresql:5433/x", parts(null, false, "x")],
      ["psql:///x", parts(null, false, "x")],
      [
        "postgres://kraken:pw@db1:5433,db2,[::1]:5434/sensors?target_session_attrs=read-write",
        parts("kraken", true, "sensors"),
      ],
      ["postgres://%2Fvar%2Frun%2Fpostgresql,db2:5433/x", parts(null, false, "x")],
      ["postgresql://db1,db2?load_balance_hosts=random", parts(null, false, null)],
      ["db:5432", null],
      ["mongodb://u:p@db/x", null],
      ["", null],
      [null, null],
    ];
    for (const [host, expected] of cases) {
      assert.deepEqual(postgresUrlParts(host), expected, host);
    }
  });

  it("steps a decimal field to the next whole number with the arrow keys", () => {
    assert.equal(stepWhole("2", 1, 0.1, 60), 3);
    assert.equal(stepWhole("2.5", 1, 0.1, 60), 3);
    assert.equal(stepWhole("2.5", -1, 0.1, 60), 2);
    assert.equal(stepWhole("1", -1, 0.1, 60), 0.1);
    assert.equal(stepWhole("60", 1, 0.1, 60), 60);
    assert.equal(stepWhole("", 1, 0.1, 60, 2), 3);
    assert.equal(stepWhole("", -1, 0.1, 60, 2), 1);
    assert.equal(stepWhole("abc", 1, 0.1, 60, 2), 3);
    assert.equal(stepWhole("", -1, null, null), -1);
    assert.equal(stepWhole("-1.5", -1, null, null), -2);
    const timeout = fieldControl(field("config_db_timeout"));
    assert.equal(timeout.control.step, "any");
    timeout.control.value = "2";
    assert.equal(key(timeout.control, "ArrowUp").defaultPrevented, true);
    assert.equal(timeout.control.value, "3");
    assert.equal(timeout.control.classList.contains("input--changed"), true);
    key(timeout.control, "ArrowDown");
    key(timeout.control, "ArrowDown");
    assert.equal(timeout.control.value, "1");
    timeout.control.value = "";
    key(timeout.control, "ArrowUp");
    assert.equal(timeout.control.value, String(field("config_db_timeout").default + 1));
    assert.equal(key(timeout.control, "Enter").defaultPrevented, false);
    // Integer fields step from a whole minimum anyway: the browser handles them.
    assert.equal(key(fieldControl(field("session_days")).control, "ArrowUp").defaultPrevented, false);
  });

  it("shows the whole host in the tooltip of a host field", () => {
    assert.deepEqual(
      ["config_db_host", "data_db_host", "mqtt_hosts", "config_db_username", "mqtt_topics"].map(isHostField),
      [true, true, true, false, false],
    );
    const host = fieldControl(field("config_db_host"));
    assert.equal(host.control.title, host.control.value);
    type(host.control, "mongodb://kraken:********@db1.example.com:27017,db2.example.com:27017/?replicaSet=rs0");
    assert.equal(
      host.control.title,
      "mongodb://kraken:********@db1.example.com:27017,db2.example.com:27017/?replicaSet=rs0",
    );
    assert.equal(fieldControl(field("mqtt_hosts")).control.title, fieldControl(field("mqtt_hosts")).control.value);
    // Other fields have no tooltip
    assert.equal(fieldControl(field("config_db_username")).control.title, "");
    assert.equal(fieldControl(field("log_level")).control.title, "");
  });

  it("names the part of the host, that overrides a field", () => {
    const cases = [
      ["config_db_username", "the credentials"],
      ["config_db_password", "the credentials"],
      ["data_db_username", "the user name"],
      ["data_db_password", "the password"],
      ["data_db_name", "the database name"],
      ["mqtt_hosts", "it"],
    ];
    for (const [name, part] of cases) {
      assert.equal(
        overrideNoteText(name),
        `Taken from the host URL. Remove ${part} from the host URL to set it here.`,
        name,
      );
    }
  });

  it("shows the host tag with a lock", () => {
    const tag = sourceTag("host");
    assert.equal(tag.textContent, "host URL");
    assert.ok(tag.classList.contains("source-tag--host"));
    assert.ok(tag.querySelector(".icon--lock"));
  });

  it("locks a field while it is overridden and restores it", () => {
    const control = fieldControl(field("config_db_name"));
    const hint = control.el.querySelector(".admin-override");
    assert.equal(hint.hidden, true);
    type(control.control, "typed");
    control.setOverride("kraken");
    assert.equal(control.control.disabled, true);
    assert.equal(control.control.value, "kraken");
    assert.equal(control.control.classList.contains("input--changed"), false);
    assert.equal(control.changed(), false);
    assert.equal(hint.hidden, false);
    assert.equal(hint.textContent, "Taken from the host URL. Remove it from the host URL to set it here.");
    // The note names what has to be removed from the host to set the field here
    // The fixture predates the data_db group, so its fields are built from those of the config database.
    const dataName = fieldControl({ ...field("config_db_name"), name: "data_db_name" });
    assert.equal(dataName.el.querySelector(".admin-override").textContent, overrideNoteText("data_db_name"));
    const dataPassword = fieldControl({ ...field("config_db_password"), name: "data_db_password" });
    assert.equal(dataPassword.el.querySelector(".admin-override").textContent, overrideNoteText("data_db_password"));
    assert.equal(control.el.querySelector(".source-tag").textContent, "host URL");
    control.setOverride(null);
    assert.equal(control.control.disabled, false);
    assert.equal(control.control.value, "sensor_config");
    assert.equal(control.el.querySelector(".source-tag").textContent, "set here");
    assert.equal(hint.hidden, true);
    // A field with a hint hides it while overridden; an environment lock stays
    const hosts = fieldControl(field("mqtt_hosts"));
    const lockedHint = hosts.el.querySelector(".field__hint");
    hosts.setOverride("x");
    assert.equal(lockedHint.hidden, true);
    hosts.setOverride(null);
    assert.equal(lockedHint.hidden, false);
    assert.equal(hosts.control.disabled, true);
  });

  it("locks a password while it is overridden and restores it", () => {
    const control = fieldControl(field("mqtt_password"));
    const input = control.control;
    const clearButton = control.el.querySelector(".admin-secret__clear");
    const override = control.el.querySelector(".admin-override");
    type(input, "typed");
    control.setOverride(MASK);
    assert.equal(input.disabled, true);
    assert.equal(input.value, "");
    assert.equal(input.placeholder, MASK);
    assert.equal(clearButton.hidden, true);
    assert.equal(override.hidden, false);
    assert.equal(control.changed(), false);
    assert.equal(control.el.querySelector(".source-tag").textContent, "host URL");
    control.setOverride("Not set");
    assert.equal(input.placeholder, "Not set");
    control.setOverride(null);
    assert.equal(input.disabled, false);
    assert.equal(input.placeholder, MASK);
    assert.equal(clearButton.hidden, false);
    assert.equal(override.hidden, true);
    assert.equal(control.changed(), false);
    // Unset, not stored here: Clear stays hidden
    const unset = fieldControl({ ...field("mqtt_password"), source: "default", is_set: false });
    unset.setOverride(null);
    assert.equal(unset.control.placeholder, "Not set");
    assert.equal(unset.el.querySelector(".admin-secret__clear").hidden, true);
    // Set by the environment: the lock note is hidden while overridden
    const locked = fieldControl(field("config_db_password"));
    const lockNote = [...locked.el.querySelectorAll(".field__hint")].find((el) => el.textContent.startsWith("Set by"));
    locked.setOverride(MASK);
    assert.equal(lockNote.hidden, true);
    locked.setOverride(null);
    assert.equal(lockNote.hidden, false);
    assert.equal(locked.control.disabled, true);
    assert.equal(locked.el.querySelector(".admin-secret__clear").hidden, false);
  });

  it("finds the passwords to enter again because their server changes", () => {
    const host = fieldControl(field("config_db_host"));
    const passwordField = { ...field("config_db_password"), sent_to: ["config_db_host"] };
    const environment = fieldControl(passwordField);
    const names = (controls) => passwordsToEnter(controls).map((control) => control.name);
    assert.deepEqual(names([host, environment]), []);
    type(host.control, "mongodb://other:27017");
    assert.deepEqual(names([host, environment]), ["config_db_password"]);
    // Only with its server among the controls
    assert.deepEqual(names([environment]), []);
    // A stored password, unless a new one is typed or it is cleared
    const stored = fieldControl({ ...passwordField, locked: false, source: "ui" });
    assert.deepEqual(names([host, stored]), ["config_db_password"]);
    type(stored.control, "new");
    assert.deepEqual(names([host, stored]), []);
    type(stored.control, "");
    click(stored.el.querySelector(".admin-secret__clear"));
    assert.deepEqual(names([host, stored]), []);
    // Not a password that is not set or a default of the settings file, nor one the host URI replaces
    assert.deepEqual(names([host, fieldControl({ ...passwordField, is_set: false })]), []);
    assert.deepEqual(names([host, fieldControl({ ...passwordField, locked: false, source: "default" })]), []);
    const replaced = fieldControl(passwordField);
    linkHostCredentials([host, replaced]);
    type(host.control, "mongodb://user:pw@other:27017");
    assert.equal(replaced.overridden(), true);
    assert.deepEqual(names([host, replaced]), []);
    // Plain fields have no server
    assert.deepEqual(names([host, fieldControl(field("config_db_name"))]), []);
  });

  it("locks username and password while the host has credentials, also while typing", () => {
    const controls = ["config_db_host", "config_db_username", "config_db_password"].map((name) =>
      fieldControl(field(name)),
    );
    const [host, username, password] = controls;
    linkHostCredentials(controls);
    assert.equal(username.control.disabled, false);
    assert.equal(username.control.value, "kraken");
    type(host.control, "mongodb://ad%40min:pw@db/x");
    assert.equal(username.control.disabled, true);
    assert.equal(username.control.value, "ad@min");
    assert.equal(password.control.placeholder, MASK);
    assert.deepEqual(changedValues(controls), { config_db_host: "mongodb://ad%40min:pw@db/x" });
    type(host.control, "mongodb://admin@db/x");
    assert.equal(password.control.placeholder, "Not set");
    type(host.control, "mongodb://db/x");
    assert.equal(username.control.disabled, false);
    assert.equal(username.control.value, "kraken");
    assert.equal(password.control.disabled, true); // Still set by the environment
    // A host without username and password fields, and controls without a host
    const alone = [fieldControl(field("config_db_host"))];
    linkHostCredentials(alone);
    type(alone[0].control, "mongodb://u:p@db");
    linkHostCredentials([fieldControl(field("mqtt_hosts"))]);
  });

  it("shows the example of a field in its empty input, else its default", () => {
    const smtp = {
      ...field("config_db_name"),
      name: "email_host",
      source: "default",
      is_set: false,
      value: null,
      default: null,
      placeholder: "smtp+ssl://example.com",
    };
    const server = fieldControl(smtp);
    assert.equal(server.control.placeholder, "smtp+ssl://example.com");
    assert.equal(server.control.value, "");
    assert.ok(server.control.classList.contains("input--mono"));
    assert.equal(placeholderOf({ default: 2 }), "2");
    assert.equal(placeholderOf({ default: null, placeholder: null }), "Not set");
    assert.equal(placeholderOf({}), "Not set");
    // The SMTP server replaces no other field
    const port = fieldControl({ ...field("realtime_history_size"), name: "email_timeout" });
    linkHostCredentials([server, port]);
    type(server.control, "smtp+tls://mail.example.com:2525");
    assert.equal(port.control.disabled, false);
    assert.equal(server.control.title, "smtp+tls://mail.example.com:2525");
  });

  it("locks the parts given in the PostgreSQL URL, also while typing", () => {
    const like = (name, base) => ({
      ...field(base),
      name,
      locked: false,
      source: "default",
      is_set: false,
      value: null,
      default: null,
    });
    const controls = [
      fieldControl(like("data_db_host", "config_db_name")),
      fieldControl(like("data_db_username", "config_db_name")),
      fieldControl(like("data_db_password", "mqtt_password")),
      fieldControl({ ...like("data_db_name", "config_db_name"), value: "sensors", default: "sensors" }),
    ];
    const [host, username, password, database] = controls;
    linkHostCredentials(controls);
    assert.equal(username.control.disabled, false);
    type(host.control, "postgres://kr%40ken:pw@db/data");
    assert.equal(username.control.disabled, true);
    assert.equal(username.control.value, "kr@ken");
    assert.equal(password.control.disabled, true);
    assert.equal(password.control.placeholder, MASK);
    assert.equal(database.control.disabled, true);
    assert.equal(database.control.value, "data");
    assert.deepEqual(changedValues(controls), { data_db_host: "postgres://kr%40ken:pw@db/data" });
    // Only the given parts are locked
    type(host.control, "postgres://kraken@db");
    assert.equal(username.control.value, "kraken");
    assert.equal(password.control.disabled, false);
    assert.equal(password.control.placeholder, "Not set");
    assert.equal(database.control.disabled, false);
    assert.equal(database.control.value, "sensors");
    type(host.control, "postgres://k:pw@db1:5433,[::1]/multi");
    assert.equal(username.control.value, "k");
    assert.equal(password.control.placeholder, MASK);
    assert.equal(database.control.value, "multi");
    type(host.control, "db:5432");
    assert.equal(username.control.disabled, false);
    assert.equal(username.control.value, "");
  });

  it("locks the username and password given in the SMTP URL, also while typing", () => {
    const like = (name, base) => ({
      ...field(base),
      name,
      locked: false,
      source: "default",
      is_set: false,
      value: null,
      default: null,
    });
    const controls = [
      fieldControl(like("email_host", "config_db_name")),
      fieldControl(like("email_username", "config_db_name")),
      fieldControl(like("email_password", "mqtt_password")),
    ];
    const [host, username, password] = controls;
    linkHostCredentials(controls);
    type(host.control, "smtp+ssl://mail%40er:s3cret@mail.example.com");
    assert.equal(username.control.disabled, true);
    assert.equal(username.control.value, "mail@er");
    assert.equal(password.control.disabled, true);
    assert.equal(password.control.placeholder, MASK);
    assert.equal(username.el.querySelector(".admin-override").textContent, overrideNoteText("email_username"));
    assert.equal(
      overrideNoteText("email_password"),
      "Taken from the host URL. Remove the password from the host URL to set it here.",
    );
    assert.deepEqual(changedValues(controls), { email_host: "smtp+ssl://mail%40er:s3cret@mail.example.com" });
    // Only the given parts are locked
    type(host.control, "SMTP+TLS://mailer@mail.example.com:2525");
    assert.equal(username.control.value, "mailer");
    assert.equal(password.control.disabled, false);
    type(host.control, "smtp://:pw@mail.example.com");
    assert.equal(username.control.disabled, false);
    assert.equal(password.control.disabled, true);
    for (const url of ["smtp+tls://mail.example.com", "smtps://u:p@mail.example.com", ""]) {
      type(host.control, url);
      assert.equal(username.control.disabled, false, url);
      assert.equal(password.control.disabled, false, url);
    }
    assert.equal(smtpCredentials(null), null);
  });

  it("collects the changed values", () => {
    const controls = ["config_db_name", "config_db_timeout", "mqtt_hosts"].map((name) => fieldControl(field(name)));
    assert.deepEqual(changedValues(controls), {});
    type(controls[1].control, "5");
    assert.deepEqual(changedValues(controls), { config_db_timeout: 5 });
  });
});

describe("reset to default", () => {
  const resetOf = (control) => control.el.querySelector(".admin-reset");
  const noteOf = (control) => control.el.querySelector(".admin-applied");

  it("resets a value set on the page: the default is shown and null is sent", () => {
    const history = fieldControl(field("realtime_history_size"));
    const reset = resetOf(history);
    assert.equal(reset.hidden, false);
    assert.equal(reset.textContent, "Reset to default");
    assert.equal(reset.title, "Use the default 1000 again");
    assert.equal(noteOf(history).hidden, true);
    assert.equal(history.changed(), false);
    click(reset);
    assert.equal(history.control.value, "1000");
    assert.equal(history.changed(), true);
    assert.equal(history.value(), null);
    assert.deepEqual(changedValues([history]), { realtime_history_size: null });
    assert.ok(history.control.classList.contains("input--changed"));
    assert.equal(reset.hidden, true);
    assert.equal(noteOf(history).hidden, false);
    assert.equal(noteOf(history).textContent, "Reset to the default. It is applied with Save changes.");
    // Typing takes it back
    type(history.control, "2000");
    assert.equal(history.value(), 2000);
    assert.equal(reset.hidden, false);
    assert.equal(noteOf(history).hidden, true);
    // So does the stored value again
    click(reset);
    history.reset();
    assert.equal(history.changed(), false);
    assert.equal(history.control.value, "5000");
  });

  it("resets a choice and a value without a default", () => {
    const level = fieldControl(field("log_level"));
    click(resetOf(level));
    assert.equal(level.control.value, "INFO");
    assert.equal(level.value(), null);
    const username = fieldControl(field("config_db_username"));
    assert.equal(resetOf(username).title, "Use the default again");
    click(resetOf(username));
    assert.equal(username.control.value, "");
    assert.equal(username.value(), null);
  });

  it("is only offered for values set on the page, not while replaced", () => {
    const fallback = fieldControl({ ...field("realtime_history_size"), source: "default" });
    assert.equal(resetOf(fallback).hidden, true);
    const locked = fieldControl({ ...field("realtime_history_size"), source: "environment", locked: true });
    assert.equal(resetOf(locked).hidden, true);
    const name = fieldControl(field("config_db_username"));
    click(resetOf(name));
    name.setOverride("from the host");
    assert.equal(resetOf(name).hidden, true);
    assert.equal(name.changed(), false);
    name.setOverride(null);
    assert.equal(resetOf(name).hidden, false);
    assert.equal(name.value(), "kraken");
  });
});

describe("admin settings sections", () => {
  it("renders connection test results", () => {
    const ok = testResult(TEST_OK);
    assert.match(ok.className, /admin-result--ok/);
    assert.equal(ok.textContent, "Connected to MongoDB 7.0.14 · 12 ms");
    assert.equal(testResult({ ok: true, message: "Connected", latency_ms: null }).textContent, "Connected");
    // Connected, but something else does not work: a warning, with the latency
    const warned = testResult({ ok: true, message: "Connected. No SELECT.", latency_ms: 3, warning: true });
    assert.match(warned.className, /admin-result--warning/);
    assert.ok(warned.querySelector(".icon--warning"));
    assert.equal(warned.textContent, "Connected. No SELECT · 3 ms");
    const failed = testResult(data().test_fail);
    assert.match(failed.className, /admin-result--error/);
    assert.ok(failed.querySelector(".icon--cross"));
    assert.match(failed.textContent, /^Cannot connect to the configuration database/);
  });

  it("renders a testable section and reports tests", () => {
    const [configDb] = sectionsOf(settings().fields);
    const tested = [];
    const section = buildSection(configDb, { onTest: (value) => tested.push(value) });
    assert.equal(section.el.querySelector("h2").textContent, "Kraken configMongoDB of the sensor daemon");
    assert.equal(section.controls.length, 5);
    // The host spans the whole line, the other fields share it
    assert.deepEqual(
      [...section.el.querySelectorAll(".admin-field--wide")].map((el) => el.dataset.field),
      ["config_db_host"],
    );
    const button = section.el.querySelector(".admin-test");
    click(button);
    assert.equal(tested[0], section);
    section.setTesting(true);
    assert.equal(button.disabled, true);
    assert.equal(button.textContent, "Testing …");
    section.setTesting(false);
    assert.equal(button.textContent, "Test connection");
    section.setResult(TEST_OK);
    assert.ok(section.el.querySelector(".admin-result--ok"));
    section.setResult(null);
    assert.equal(section.el.querySelector(".admin-result"), null);
  });

  it("renders the username and password locked by the credentials in the host", () => {
    const [configDb] = sectionsOf(data().settings_host_credentials.fields);
    const section = buildSection(configDb, { onTest: () => {} });
    const byName = (name) => section.controls.find((control) => control.name === name);
    assert.equal(
      byName("config_db_host").control.value,
      "mongodb://kraken:********@db.example.com:27017/sensor_config?authSource=admin",
    );
    assert.equal(byName("config_db_username").control.disabled, true);
    assert.equal(byName("config_db_username").control.value, "kraken");
    assert.equal(byName("config_db_password").control.placeholder, MASK);
    assert.equal(byName("config_db_password").el.querySelector(".source-tag").textContent, "host URL");
  });

  it("renders sections without a test and subtitle", () => {
    const web = sectionsOf(settings().fields)[2];
    const section = buildSection(web, { onTest: () => assert.fail("no test") });
    assert.equal(section.el.querySelector(".admin-test"), null);
    assert.equal(section.el.querySelector(".admin-field--wide"), null);
    const bare = buildSection({ ...web, subtitle: null }, { onTest: () => {} });
    assert.equal(bare.el.querySelector(".admin-section__sub"), null);
  });

  it("renders the startup settings", () => {
    assert.equal(startupLabel("allowed_hosts"), "Allowed hosts");
    assert.equal(startupLabel("time_zone"), "Time zone");
    const environment = {
      ...settings().environment_only,
      csrf_trusted_origins: ["https://kraken.lab", "https://b"],
      extra: null,
      empty: "",
      time_zone: undefined,
    };
    const panel = startupPanel(environment);
    const value = (name) => panel.querySelector(`[data-key="${name}"] dd`);
    assert.equal(value("allowed_hosts").textContent, "localhost, 127.0.0.1");
    assert.equal(value("csrf_trusted_origins").textContent, "https://kraken.lab, https://b");
    assert.equal(value("secret_key_configured").textContent, "Not set, a random key is used");
    assert.ok(value("secret_key_configured").querySelector(".icon--cross"));
    assert.equal(value("secure_cookies").textContent, "On");
    assert.match(value("secure_cookies").className, /admin-startup__flag--on/);
    assert.equal(value("debug").textContent, "Off");
    assert.match(value("debug").className, /admin-startup__flag--on/);
    assert.ok(value("debug").querySelector(".icon--check"));
    assert.equal(value("database_path").textContent, "/data/webui.sqlite3");
    assert.equal(value("version").textContent, "0.1.0");
    assert.equal(value("extra").textContent, "–");
    assert.equal(value("empty").textContent, "–");
    assert.equal(value("time_zone").textContent, "–");
    assert.equal(
      startupPanel({ secret_key_configured: true, csrf_trusted_origins: [] }).textContent.includes("Configured"),
      true,
    );
    const debug = startupPanel({ debug: true }).querySelector("dd");
    assert.equal(debug.textContent, "On, do not use in production");
    assert.ok(debug.querySelector(".icon--warning"));
    assert.deepEqual(
      startupEntries({ zz: 1, version: "1", debug: false, allowed_hosts: [] }).map(([name]) => name),
      ["allowed_hosts", "debug", "version", "zz"],
    );
  });
});

describe("admin users helpers", () => {
  const users = () => data().users;
  const userBy = (name) => users().find((user) => user.username === name);

  it("describes the roles", () => {
    assert.equal(roleLabel("editor"), "Editor");
    assert.equal(roleLabel("other"), "other");
    assert.match(roleTag("admin").className, /role-tag--admin/);
    const cards = roleCards();
    assert.deepEqual(
      [...cards.querySelectorAll(".tag")].map((tag) => tag.textContent),
      ["viewer", "editor", "admin"],
    );
  });

  it("joins and splits names", () => {
    assert.equal(fullName(userBy("alice")), "Alice Adams");
    assert.equal(fullName(userBy("dave")), "");
    assert.deepEqual(splitName(" Alice  Mary Smith "), { first_name: "Alice", last_name: "Mary Smith" });
    assert.deepEqual(splitName("Ada"), { first_name: "Ada", last_name: "" });
    assert.deepEqual(splitName(""), { first_name: "", last_name: "" });
  });

  it("sends only the changed fields of the edit form", () => {
    // A full name can be split in several ways: an unchanged one keeps the first and last name as they are
    const user = { first_name: "Mary Ann", last_name: "van der Berg", email: "mary@example.com" };
    const form = (name, email) => ({ ...splitName(name), email });
    assert.deepEqual(changedDetails(user, form("Mary Ann van der Berg", "mary@example.com")), {});
    assert.deepEqual(changedDetails(user, form(" Mary  Ann van der Berg ", "m@example.com")), {
      email: "m@example.com",
    });
    assert.deepEqual(changedDetails(user, form("Mary Berg", "mary@example.com")), {
      first_name: "Mary",
      last_name: "Berg",
    });
    assert.deepEqual(changedDetails(user, form("", "")), { first_name: "", last_name: "", email: "" });
    // Fields that are not given are not changed
    assert.deepEqual(changedDetails(user, {}), {});
    assert.deepEqual(changedDetails(user, { last_name: "Berg" }), { first_name: "", last_name: "Berg" });
    assert.deepEqual(changedDetails(user, { first_name: "Mary" }), { first_name: "Mary", last_name: "" });
    // A new username, the same one is no change
    const named = { ...user, username: "mary" };
    assert.deepEqual(changedDetails(named, { username: "mary" }), {});
    assert.deepEqual(changedDetails(named, { username: "maryann", email: "mary@example.com" }), {
      username: "maryann",
    });
  });

  it("warns when only one admin is left", () => {
    assert.equal(activeAdmins(users()).length, 1);
    assert.match(
      singleAdminNotice(users(), ADMIN_ID).textContent,
      /^alice is the only admin\. Make another user admin/,
    );
    assert.match(singleAdminNotice(users(), 99).textContent, /cannot be demoted, deactivated or deleted/);
    const twoAdmins = users().map((user) => (user.username === "bob" ? { ...user, role: "admin" } : user));
    assert.equal(singleAdminNotice(twoAdmins, ADMIN_ID), null);
    // The own role can be changed while another active admin is left
    assert.equal(canChangeOwnRole(users(), ADMIN_ID), false);
    assert.equal(canChangeOwnRole(twoAdmins, ADMIN_ID), true);
    const inactive = twoAdmins.map((user) => (user.username === "bob" ? { ...user, is_active: false } : user));
    assert.equal(canChangeOwnRole(inactive, ADMIN_ID), false);
  });

  it("renders the row of the current user", () => {
    const calls = [];
    const row = userRow(userBy("alice"), {
      staged: undefined,
      isSelf: true,
      roleLocked: true,
      onRole: () => {},
      onEdit: () => calls.push("edit"),
      onPassword: () => calls.push("password"),
      onActive: () => {},
      onDelete: () => {},
    });
    assert.equal(row.querySelector(".admin-you").textContent, "you");
    assert.equal(row.querySelector("select").disabled, true);
    assert.equal(row.querySelector("select").title, OWN_ROLE_LOCKED);
    assert.equal(row.querySelector("label").textContent, "Role of alice");
    assert.equal(row.querySelector(".table__sub").textContent, "Alice Adams");
    assert.equal(row.querySelector(".admin-email").textContent, "alice@example.com");
    assert.equal(row.querySelector(".table__actions").textContent, "Edit · Change password");
    click(row.querySelector(".admin-action--edit"));
    click(row.querySelector(".admin-action--password"));
    assert.deepEqual(calls, ["edit", "password"]);
  });

  it("renders staged roles and the actions of other users", () => {
    const calls = [];
    const callbacks = {
      onRole: (role) => calls.push(["role", role]),
      onEdit: () => calls.push(["edit"]),
      onPassword: () => {},
      onActive: (active) => calls.push(["active", active]),
      onDelete: () => calls.push(["delete"]),
    };
    const row = userRow(userBy("carol"), { staged: "editor", isSelf: false, ...callbacks });
    const select = row.querySelector("select");
    assert.equal(select.value, "editor");
    assert.match(select.className, /admin-select--changed/);
    assert.equal(select.title, "Changed from Viewer, not saved yet");
    select.value = "admin";
    select.dispatchEvent(new Event("change"));
    click(row.querySelector(".admin-action--edit"));
    click(row.querySelector(".admin-action--active"));
    click(row.querySelector(".admin-action--delete"));
    assert.deepEqual(calls, [["role", "admin"], ["edit"], ["active", false], ["delete"]]);
    assert.equal(row.querySelector(".table__actions").textContent, "Edit · Reset password · Deactivate · Delete");
    // Users without an email address show a dash
    assert.equal(row.querySelector(".admin-email").textContent, "–");
    assert.equal(row.querySelector(".admin-email span").title, "No email address");
    assert.equal(row.querySelector(".admin-date").textContent, "Never");
    const plain = userRow(userBy("bob"), { staged: undefined, isSelf: false, ...callbacks });
    assert.equal(plain.querySelector("select").hasAttribute("title"), false);
    assert.doesNotMatch(plain.querySelector("select").className, /changed/);
    assert.match(plain.querySelector(".admin-date").textContent, /^2026-/);
    assert.equal(plain.querySelector(".admin-unconfirmed"), null);
    // An address the user has not confirmed yet is marked
    const unconfirmed = userRow(
      { ...userBy("bob"), email_verified: false },
      { staged: undefined, isSelf: false, ...callbacks },
    );
    assert.equal(unconfirmed.querySelector(".admin-email").textContent, "bob@example.comnot confirmed");
    assert.match(unconfirmed.querySelector(".admin-unconfirmed").title, /has not opened the link/);
    assert.equal(unconfirmed.querySelector(".admin-confirmed"), null);
    assert.equal(plain.querySelector(".admin-confirmed"), null);
    // A confirmed address is marked as well
    const confirmed = userRow(
      { ...userBy("bob"), email_verified: true },
      { staged: undefined, isSelf: false, ...callbacks },
    );
    assert.equal(confirmed.querySelector(".admin-email").textContent, "bob@example.comconfirmed");
    assert.match(confirmed.querySelector(".admin-confirmed").title, /opened the link/);
    assert.equal(confirmed.querySelector(".admin-unconfirmed"), null);
    // A user who must still change the password an admin set is marked next to the state
    assert.equal(plain.querySelector(".admin-password-pending"), null);
    const pending = userRow(
      { ...userBy("bob"), must_change_password: true },
      { staged: undefined, isSelf: false, ...callbacks },
    );
    assert.equal(pending.querySelector(".admin-password-pending").textContent, PASSWORD_PENDING);
    assert.equal(pending.querySelector(".admin-password-pending").title, PASSWORD_PENDING_HINT);
    const disabled = userRow(userBy("dave"), { staged: undefined, isSelf: false, ...callbacks });
    assert.equal(disabled.className, "is-disabled");
    assert.equal(disabled.querySelector(".table__sub"), null);
    assert.equal(disabled.querySelector(".state-icon").textContent, "No");
    assert.equal(disabled.querySelector(".table__actions").textContent, "Edit · Reactivate · Delete");
    click(disabled.querySelector(".admin-action--active"));
    assert.deepEqual(calls.at(-1), ["active", true]);
    assert.equal(detailRow(userBy("bob"), "x").querySelector("td").getAttribute("colspan"), "6");
  });

  it("renders the password form", async () => {
    let answer = ["Too short."];
    const submitted = [];
    let cancelled = 0;
    const form = passwordForm(userBy("bob"), {
      onSubmit: async (password) => (submitted.push(password), answer),
      onCancel: () => cancelled++,
    });
    assert.match(form.el.textContent, new RegExp(PASSWORD_HINT));
    form.input.value = "short";
    form.el.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    assert.deepEqual(submitted, ["short"]);
    assert.equal(form.error.hidden, false);
    assert.equal(form.error.textContent, "Too short.");
    assert.equal(form.input.getAttribute("aria-invalid"), "true");
    answer = [];
    await form.submit();
    assert.equal(form.error.hidden, true);
    assert.equal(form.input.getAttribute("aria-invalid"), "false");
    click(form.el.querySelector("button[type=button]"));
    assert.equal(cancelled, 1);
  });

  it("renders form fields and shows the errors of the API on them", () => {
    const input = document.createElement("input");
    const plain = formField("email", "Email", input);
    assert.equal(plain.el.textContent, "Email");
    assert.equal(plain.control, input);
    assert.equal(plain.error.dataset.errorOf, "email");
    const hinted = formField("name", "Name", document.createElement("input"), "optional");
    assert.equal(hinted.el.querySelector(".field__hint").textContent, "optional");
    const other = { error: document.createElement("span") };
    const alert = document.createElement("div");
    showFieldErrors({ email: plain, first_name: hinted, last_name: hinted, other }, alert, {
      first_name: ["A."],
      last_name: ["B."],
      other: ["C."],
      unknown: ["D."],
      more: ["E."],
    });
    assert.equal(hinted.error.textContent, "A. B.");
    assert.equal(hinted.control.getAttribute("aria-invalid"), "true");
    assert.equal(other.error.textContent, "C.");
    assert.equal(alert.textContent, "D. E.");
    assert.equal(plain.error.hidden, true);
    showFieldErrors({ email: plain, other }, alert, "Down.");
    assert.equal(alert.textContent, "Down.");
    assert.equal(other.error.hidden, true);
  });

  it("renders the form to change the username, name and email address", async () => {
    let answer = { email: ["Taken."], last_name: ["Long."], username: ["A user named 'lab' already exists."] };
    const sent = [];
    let cancelled = 0;
    const form = editForm(userBy("alice"), {
      onSubmit: async (value) => (sent.push(value), answer),
      onCancel: () => cancelled++,
    });
    const { username, name, email } = form.inputs;
    assert.equal(username.value, "alice");
    assert.equal(name.value, "Alice Adams");
    assert.equal(email.value, "alice@example.com");
    assert.equal(form.el.getAttribute("aria-label"), "Username, name and email of alice");
    assert.deepEqual(Object.keys(form.fields), ["username", "name", "email"]);
    assert.equal(form.fields.username.el.firstChild.textContent, "Username");
    username.value = " lab ";
    name.value = " Alice  Adams ";
    email.value = " BOB@example.com ";
    form.el.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    assert.deepEqual(sent, [{ username: "lab", first_name: "Alice", last_name: "Adams", email: "BOB@example.com" }]);
    const error = (field) => form.el.querySelector(`[data-error-of="${field}"]`);
    assert.equal(error("username").textContent, "A user named 'lab' already exists.");
    assert.equal(username.getAttribute("aria-invalid"), "true");
    assert.equal(error("email").textContent, "Taken.");
    assert.equal(error("name").textContent, "Long.");
    assert.equal(email.getAttribute("aria-invalid"), "true");
    assert.equal(form.alert.hidden, true);
    answer = "Server down";
    assert.equal(await form.submit(), "Server down");
    assert.equal(error("email").hidden, true);
    assert.equal(email.hasAttribute("aria-invalid"), false);
    assert.equal(form.alert.textContent, "Server down");
    answer = null;
    assert.equal(await form.submit(), null);
    assert.equal(form.alert.hidden, true);
    click(form.el.querySelector("button[type=button]"));
    assert.equal(cancelled, 1);
  });

  it("creates users and shows the errors", async () => {
    let answer = {
      username: ["A username is required."],
      password: ["Too short.", "Too common."],
      first_name: ["Long."],
      last_name: ["Longer."],
      email: ["Taken."],
      other: ["Unknown."],
    };
    const sent = [];
    const panel = createPanel({ onCreate: async (value) => (sent.push(value), answer) });
    const error = (name) => panel.el.querySelector(`[data-error-of="${name}"]`);
    const { username, name, email, password, radios } = panel.inputs;
    username.value = " erin ";
    name.value = "Erin Evans";
    email.value = " erin@example.com ";
    password.value = "pw";
    radios[1].checked = true;
    panel.el.querySelector("form").dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    assert.deepEqual(sent[0], {
      username: "erin",
      first_name: "Erin",
      last_name: "Evans",
      email: "erin@example.com",
      role: "editor",
      password: "pw",
      send_welcome: false,
      include_password: false,
    });
    assert.equal(error("username").textContent, "A username is required.");
    assert.equal(error("password").textContent, "Too short. Too common.");
    assert.equal(error("name").textContent, "Long. Longer.");
    assert.equal(error("email").textContent, "Taken.");
    assert.equal(email.getAttribute("aria-invalid"), "true");
    assert.equal(username.getAttribute("aria-invalid"), "true");
    assert.equal(panel.alert.textContent, "Unknown.");
    answer = { role: ["Must be one of viewer, editor, admin."] };
    await panel.submit();
    assert.equal(error("username").hidden, true);
    assert.equal(username.hasAttribute("aria-invalid"), false);
    assert.equal(panel.alert.hidden, true);
    assert.match(panel.el.querySelector(".admin-radios").textContent, /Must be one of/);
    answer = "Server down";
    await panel.submit();
    assert.equal(panel.alert.hidden, false);
    assert.equal(panel.alert.textContent, "Server down");
    answer = null;
    await panel.submit();
    assert.equal(panel.alert.hidden, true);
    assert.equal(panel.status.textContent, "Created erin.");
    assert.equal(username.value, "");
    assert.equal(name.value, "");
    assert.equal(email.value, "");
    assert.equal(password.value, "");
    assert.equal(radios[0].checked, true);
  });
});
