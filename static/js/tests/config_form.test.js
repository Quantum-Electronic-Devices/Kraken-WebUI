import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { DATA_DB_AVAILABLE, copyDataDb, hasDataDbField, keepDataDb, withoutDataDb } from "../config/data_db.js";
import { applyClientErrors, applyErrors, fieldMessage, locText, relevantErrors } from "../config/errors.js";
import { buildControl, buildForm, clearMarks, markControl } from "../config/form.js";
import { setKnownNodes } from "../config/nodes.js";
import { FIELD_TOOLTIPS, FUNCTION_CALL_TOOLTIPS, fieldTitle, fieldTooltip } from "../config/present.js";
import { NODE_ID, collectionOf, data, documentsOf, fakeCollection, field, schema } from "./config_fixtures.js";
import { click, type } from "./helpers.js";

const SERVER_FIELDS = ["id", "date_created", "date_modified", "type"];
const strip = (doc) =>
  Object.fromEntries(Object.entries(doc).filter(([key]) => !SERVER_FIELDS.includes(key) && key !== "_invalid"));
const ctx = (extra = {}) => ({
  readOnly: false,
  references: {},
  nodeIds: [],
  onChange: () => {},
  slug: "things",
  unique: new Set(),
  ...extra,
});

// The database section of a channel, as described by GET /api/config/schema/ (configdb.schema.database_field())
const DATABASE = {
  name: "database",
  title: "Database",
  description: "Storage backend",
  required: false,
  nullable: false,
  read_only: false,
  has_default: false,
  constraints: {},
  type: "object",
  widget: "fieldset",
  fields: [
    {
      name: "enabled",
      title: "Store data in database",
      description: "The data of this channel is stored in the sensor data database. The sensor is read either way.",
      required: false,
      nullable: false,
      read_only: false,
      has_default: true,
      default: false,
      constraints: {},
      type: "boolean",
      widget: "checkbox",
    },
    {
      name: "label",
      title: "Database label",
      description: "The name of the channel in the database.",
      required: true,
      nullable: false,
      read_only: false,
      has_default: false,
      constraints: {},
      type: "string",
      widget: "text",
    },
  ],
};
const UNCONFIGURED = {
  available: false,
  configured: false,
  reason: "No host of the sensor data database is configured on the settings page.",
};
const UNREACHABLE = { available: false, configured: true, reason: "OperationalError: connection refused" };

/** Set the value of an input and fire the input event (like typing). */
function select(el, value) {
  el.value = value;
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

const labels = (el) => [...el.querySelectorAll(".config-field__title, .checkbox")].map((node) => node.textContent);

/** Build a single control and read its value: [value, errors]. */
function readOne(desc, value, extra) {
  const control = buildControl(desc, value, ctx(extra));
  const errors = [];
  return {
    control,
    value: control.read(errors, [desc.name]),
    errors,
    input: control.el.querySelector("input, select, textarea"),
  };
}

describe("config form: real collections", () => {
  for (const collection of schema().collections) {
    it(`round-trips the ${collection.slug} documents`, () => {
      for (const doc of data().documents[collection.slug].documents.filter((item) => !item._invalid)) {
        const form = buildForm(collection, doc, { references: { hosts: documentsOf("hosts") }, nodeIds: [NODE_ID] });
        const { value, errors } = form.read();
        assert.deepEqual(errors, []);
        assert.deepEqual(value, strip(doc));
      }
    });
  }

  it("renders the Tinkerforge sensor like the design", () => {
    const form = buildForm(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors")[0]);
    const legends = [...form.el.querySelectorAll("legend")].map((node) => node.firstChild.textContent);
    assert.deepEqual(legends, ["General", "Channels", "Database", "Database", "On connect"]);
    assert.deepEqual(labels(form.el.querySelector(".config-general")), ["Label", "UID", "Description", "Enabled"]);
    assert.equal(
      form.el.querySelector(".config-general").children[1].querySelector(".field__hint").textContent,
      "integer · required · unique among Tinkerforge sensors · 0 … 4\u00a0294\u00a0967\u00a0295 · base58 Dm6",
    );
    const [channel] = form.el.querySelectorAll(".config-item");
    assert.deepEqual(labels(channel), [
      "Topic",
      "Unit",
      "Description",
      "Interval",
      "Publish value only on change",
      "Store data in database",
      "Database label",
    ]);
    assert.equal(
      channel.querySelector("[name=trigger_only_on_change]").closest("label").title,
      "Uncheck, if you want evenly spaced data",
    );
    assert.equal(form.el.querySelector("[name=enabled]").closest("label").hasAttribute("title"), false);
    assert.equal(channel.querySelector("label").textContent, "sid (key)");
    assert.equal(
      channel.querySelector("[name=interval]").closest(".field").querySelector(".field__hint").textContent,
      "required · 0 … 4 294 967.295",
    );
    assert.equal(form.el.querySelector(".config-add").textContent, "+ Add channel");
    // Read-only fields are not part of the form
    assert.equal(form.el.querySelector("[name=id], [name=date_created]"), null);
  });

  it("gives the fields of the function calls of a generic sensor their tooltips", () => {
    const form = buildForm(collectionOf("generic-sensors"), documentsOf("generic-sensors")[0], {
      references: { hosts: documentsOf("hosts") },
    });
    const tooltip = (name) => {
      const titles = [...form.el.querySelectorAll(`[name=${name}]`)].map((input) => input.closest(".field").title);
      // on_connect (two calls), on_read, on_after_read and on_disconnect (empty) share them
      assert.equal(titles.length, 3);
      assert.equal(new Set(titles).size, 1);
      return titles[0];
    };
    for (const name of ["function", "args", "kwargs"]) {
      assert.equal(tooltip(name), FUNCTION_CALL_TOOLTIPS[name]);
    }
    // The other fields of a function call and of the sensor have none
    assert.equal(form.el.querySelector("[name=timeout]").closest(".field").hasAttribute("title"), false);
    assert.equal(form.el.querySelector("[name=driver]").closest(".field").hasAttribute("title"), false);
  });

  it("explains when the function calls of a generic sensor run, with the current interval", () => {
    const form = buildForm(collectionOf("generic-sensors"), documentsOf("generic-sensors")[0], {
      references: { hosts: documentsOf("hosts") },
    });
    document.body.append(form.el);
    const legends = Object.fromEntries(
      [...form.el.querySelectorAll("legend")].map((item) => [item.firstChild.textContent, item]),
    );
    assert.equal(legends["On connect"].title, "Run once when the device is initialized");
    assert.equal(legends["On after read"].title, "Run after every read attempt");
    assert.equal(legends["On disconnect"].title, "Run once before disconnecting the device");
    // The interval is filled in when the mouse enters, the interval field's name while it is empty
    const onRead = legends["On read"];
    const interval = form.el.querySelector("[name=interval]");
    type(interval, "2.5");
    onRead.dispatchEvent(new Event("mouseenter"));
    assert.equal(onRead.title, "Run every 2.5 seconds. The return value is published.");
    type(interval, " ");
    onRead.dispatchEvent(new Event("mouseenter"));
    assert.equal(onRead.title, "Run every interval seconds. The return value is published.");
    form.el.remove();
    // Outside of a form there is no interval
    const alone = buildControl(field("on_read", "fieldset", { fields: [field("function", "text")] }), {}, ctx());
    assert.equal(alone.el.querySelector("legend").title, "Run every interval seconds. The return value is published.");
  });

  it("shows the function call tooltips in the on_connect calls of a Tinkerforge sensor", () => {
    const control = buildControl(
      collectionOf("tinkerforge-sensors").form.fields.find((item) => item.name === "on_connect"),
      [{ function: "set_moving_average_configuration", args: [5, 5], kwargs: {}, timeout: 1 }],
      ctx(),
    );
    assert.equal(control.el.querySelector("[name=function]").closest(".field").title, FUNCTION_CALL_TOOLTIPS.function);
  });

  it("explains on_connect of Tinkerforge and LabNode sensors as well", () => {
    for (const slug of ["tinkerforge-sensors", "labnode-sensors"]) {
      const form = buildForm(collectionOf(slug), documentsOf(slug)[0]);
      const legend = [...form.el.querySelectorAll("legend")].find(
        (item) => item.firstChild.textContent === "On connect",
      );
      assert.equal(legend.title, "Run once when the device is initialized", slug);
    }
  });

  it("gives the function call tooltips only to the fields of a function call", () => {
    const call = field("call", "fieldset", {
      fields: [field("function", "text"), field("args", "json"), field("kwargs", "json")],
    });
    const other = field("other", "fieldset", {
      fields: [field("function", "text"), field("trigger_only_on_change", "checkbox"), field("constructor", "text")],
    });
    assert.equal(fieldTooltip(field("args", "json"), call), FUNCTION_CALL_TOOLTIPS.args);
    assert.equal(fieldTooltip(field("function", "text"), other), undefined);
    assert.equal(fieldTooltip(field("function", "text")), undefined);
    assert.equal(fieldTooltip(field("constructor", "text"), other), undefined);
    assert.equal(
      fieldTooltip(field("trigger_only_on_change", "checkbox"), call),
      FIELD_TOOLTIPS.trigger_only_on_change,
    );
    const control = buildControl(other, { function: "f" }, ctx());
    assert.equal(control.el.querySelector("[name=function]").closest(".field").hasAttribute("title"), false);
    assert.equal(
      control.el.querySelector("[name=trigger_only_on_change]").closest("label").title,
      FIELD_TOOLTIPS.trigger_only_on_change,
    );
  });

  it("updates the base58 hint while typing", () => {
    const form = buildForm(collectionOf("tinkerforge-sensors"), null);
    const uid = form.el.querySelector("[name=uid]");
    const hint = uid.closest(".field").querySelector(".field__hint");
    const fixed = "integer · required · unique among Tinkerforge sensors · 0 … 4\u00a0294\u00a0967\u00a0295";
    assert.equal(hint.textContent, fixed);
    assert.equal(hint.querySelector(".field__required").textContent, "required");
    type(uid, "125633");
    assert.equal(hint.textContent, `${fixed} · base58 Dm6`);
    assert.equal(hint.querySelector(".mono").textContent, "Dm6");
    // "required" is marked (red), "optional" is not
    assert.equal(hint.querySelector(".field__required").textContent, "required");
    const label = form.el.querySelector("[name=label]").closest(".field").querySelector(".field__hint");
    assert.equal(label.querySelector(".field__required"), null);
  });

  it("shows the unit of the Tinkerforge interval in the input box", () => {
    const form = buildForm(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors")[0]);
    const interval = form.el.querySelector(".config-item [name=interval]");
    const box = interval.closest(".input-unit");
    assert.equal(interval.getAttribute("placeholder"), "in seconds");
    assert.equal(box.querySelector(".input-unit__suffix").textContent, " s");
    const measure = box.querySelector(".input-unit__measure");
    assert.equal(measure.textContent, interval.value);
    type(interval, "2.5");
    assert.equal(measure.textContent, "2.5");
    assert.equal(form.read().value.channels[0].interval, 2.5);
    assert.equal(form.el.querySelector("[name=uid]").closest(".input-unit"), null);
  });

  it("shows seconds in the input boxes of all intervals and timeouts, and no unit in the other boxes", () => {
    const TIMES = ["enumeration_interval", "interval", "reconnect_interval", "timeout"];
    const found = new Set();
    for (const collection of schema().collections) {
      const doc = documentsOf(collection.slug)[0];
      const form = buildForm(collection, doc, { references: { hosts: documentsOf("hosts") }, nodeIds: [NODE_ID] });
      for (const input of form.el.querySelectorAll("input[name]:not([type=checkbox])")) {
        const box = input.closest(".input-unit");
        if (TIMES.includes(input.name)) {
          found.add(input.name);
          assert.equal(input.getAttribute("placeholder"), "in seconds", `${collection.slug} ${input.name}`);
          assert.equal(box.querySelector(".input-unit__suffix").textContent, " s");
        } else {
          assert.equal(box, null, `${collection.slug} ${input.name}`);
        }
      }
    }
    assert.deepEqual([...found].sort(), TIMES);
  });

  it("says that hostname and port are unique among the enabled hosts", () => {
    const form = buildForm(collectionOf("hosts"), null);
    const hint = (name) => form.el.querySelector(`[name=${name}]`).closest(".field").querySelector(".field__hint");
    assert.match(hint("hostname").textContent, / · unique among enabled hosts/);
    assert.match(hint("port").textContent, / · unique among enabled hosts/);
    assert.doesNotMatch(hint("label").textContent, /unique/);
  });

  it("uses the defaults for new documents", () => {
    const form = buildForm(collectionOf("hosts"), null);
    const { value, errors } = form.read();
    assert.deepEqual(value, {
      hostname: null,
      port: null,
      board: null,
      pad: null,
      sad: 0,
      driver: "",
      node_id: "00000000-0000-0000-0000-000000000000",
      reconnect_interval: null,
      enumeration_interval: null,
      enabled: true,
      label: null,
      description: "",
    });
    assert.deepEqual(
      errors.map((error) => error.path),
      [["driver"]],
    );
  });

  it("asks for the address that the driver of a host needs", () => {
    const form = buildForm(collectionOf("hosts"), documentsOf("hosts")[0]);
    const input = (name) => form.el.querySelector(`[name=${name}]`);
    const hint = (name) => input(name).closest(".field").querySelector(".field__hint").textContent;
    const shown = () =>
      ["hostname", "port", "board", "pad", "sad"].filter(
        (name) => !input(name).closest(".field").classList.contains("config-field--unused"),
      );
    const missing = () => form.read().errors.map((error) => [error.path[0], error.message]);
    assert.ok([...input("driver").list.options].some((option) => option.value === "linux-gpib"));
    assert.deepEqual(shown(), ["hostname", "port"]);
    assert.match(hint("hostname"), /required/);

    type(input("driver"), "linux-gpib");
    assert.deepEqual(shown(), ["board", "pad", "sad"]);
    assert.match(hint("pad"), /required/);
    assert.match(hint("sad"), /optional/);
    assert.deepEqual(missing(), [
      ["board", "This field is required"],
      ["pad", "This field is required"],
    ]);
    type(input("board"), "0");
    type(input("pad"), "5");
    type(input("sad"), "96");
    const { value, errors } = form.read();
    assert.deepEqual(errors, []);
    assert.deepEqual([value.hostname, value.port, value.board, value.pad, value.sad], [null, null, 0, 5, 96]);

    // The typed values come back with the driver, and the driver may also be replaced by a newer version
    form.replace("driver", "prologix_gpib2");
    assert.deepEqual(shown(), ["hostname", "port", "pad", "sad"]);
    form.replace("driver", "labnode");
    assert.deepEqual([form.read().value.hostname, form.read().value.sad], ["192.168.1.50", 0]);
    // The model does not check the address of a driver it does not know
    type(input("driver"), "constructor");
    assert.deepEqual(shown(), ["hostname", "port", "board", "pad", "sad"]);
    assert.match(hint("hostname"), /optional/);
    assert.equal(input("pad").placeholder, "none");
  });

  it("calls onChange on input and keeps keys that are not described", () => {
    let changes = 0;
    const form = buildForm(
      collectionOf("hosts"),
      { ...documentsOf("hosts")[0], legacy: 1, _invalid: [] },
      { onChange: () => changes++ },
    );
    type(form.el.querySelector("[name=driver]"), "x");
    select(form.el.querySelector("[name=node_id]"), "");
    form.el.dispatchEvent(new Event("submit", { cancelable: true }));
    assert.equal(changes, 2);
    assert.equal(form.read().value.legacy, 1);
    assert.equal("_invalid" in form.read().value, false);
    globalThis.document.body.append(form.el);
    form.focus();
    assert.equal(globalThis.document.activeElement, form.el.querySelector("input"));
    form.el.remove();
  });

  it("keeps the unknown keys of channels and function calls, for the server to refuse them", () => {
    const [sensor] = documentsOf("tinkerforge-sensors");
    const [channel] = sensor.channels;
    const call = { function: "f", kwargs: {}, timeout: 1, tmeout: 2 };
    const doc = { ...sensor, channels: [{ ...channel, unti: "K" }], on_connect: [call] };
    const form = buildForm(collectionOf("tinkerforge-sensors"), doc);
    type(form.el.querySelector("[name=topic]"), "sensors/new");
    const { value } = form.read();
    assert.equal(value.channels[0].unti, "K");
    assert.equal(value.channels[0].topic, "sensors/new");
    assert.equal(value.on_connect[0].tmeout, 2);
  });

  it("is read-only for non-staff users", () => {
    const form = buildForm(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors")[0], {
      readOnly: true,
    });
    assert.equal(form.el.querySelector(".config-form__lock").disabled, true);
    assert.equal(form.el.querySelector(".config-add, .config-tool"), null);
  });

  it("renders a collection without top level scalars", () => {
    const form = buildForm(fakeCollection([{ ...field("tags", "list"), items: field(null, "text") }]), null);
    assert.equal(form.el.querySelector(".config-general"), null);
    assert.deepEqual(form.read().value, { tags: [] });
  });
});

describe("config form: a new field of every widget renders without code changes", () => {
  const extra = [
    field("new_text", "text"),
    field("new_integer", "integer", { constraints: { minimum: 0 } }),
    field("new_number", "number"),
    field("new_checkbox", "checkbox"),
    field("new_select", "select", { choices: ["a", "b"] }),
    field("new_uuid", "uuid"),
    field("new_datetime", "datetime"),
    field("new_union", "int-or-string"),
    field("new_reference", "reference", { reference: "hosts" }),
    { ...field("new_fieldset", "fieldset"), fields: [field("inner", "text")] },
    { ...field("new_list", "list"), items: field(null, "integer", { title: "Number" }) },
    { ...field("new_map", "keyed-map"), values: field(null, "text", { title: "Value" }) },
    field("new_json", "json", { type: "object" }),
    field("new_widget", "colour-picker"),
  ];
  const collection = collectionOf("hosts");
  collection.form.fields.push(...extra);
  const value = {
    ...documentsOf("hosts")[0],
    new_text: "t",
    new_integer: 3,
    new_number: 1.5,
    new_checkbox: true,
    new_select: "b",
    new_uuid: NODE_ID,
    new_datetime: "2026-01-01T00:00:00Z",
    new_union: 7,
    new_reference: documentsOf("hosts")[1].id,
    new_fieldset: { inner: "i" },
    new_list: [1, 2],
    new_map: { a: "x" },
    new_json: { k: [1] },
    new_widget: "#fff",
  };

  it("renders and reads all of them", () => {
    const form = buildForm(collection, value, { references: { hosts: documentsOf("hosts") } });
    for (const item of extra) {
      assert.ok(form.el.textContent.includes(fieldTitle(item)), item.name);
    }
    const { value: read, errors } = form.read();
    assert.deepEqual(errors, []);
    assert.deepEqual(read, strip(value));
  });

  it("has the right inputs", () => {
    const form = buildForm(collection, value, { references: { hosts: documentsOf("hosts") } });
    assert.equal(form.el.querySelector("[name=new_checkbox]").type, "checkbox");
    assert.equal(form.el.querySelector("[name=new_select]").tagName, "SELECT");
    assert.equal(form.el.querySelector("[name=new_reference]").tagName, "SELECT");
    assert.equal(form.el.querySelector("[name=new_json]").tagName, "TEXTAREA");
    assert.equal(form.el.querySelector("[name=new_widget]").tagName, "TEXTAREA");
    assert.equal(form.el.querySelectorAll("[name='new_map.key']").length, 1);
  });
});

describe("config form: host references", () => {
  const hostField = field("host", "reference", { reference: "hosts" });
  const host = (id, label, driver, hostname, port) => ({ id, label, driver, hostname, port });
  const hosts = [
    host("h3", "bench 10", "generic_ethernet2", "192.0.2.10", 5025),
    host("h4", "bench 2", "generic_ethernet2", "192.0.2.2", 5025),
    host("h1", "Bench 2", "generic_gpib", "fd00::2", 1234),
    host("h2", null, "generic_ethernet2", "dmm.lab", null),
    host("tf", "Stack", "tinkerforge2", "192.0.2.60", 4223),
    host("ln", "Node", "labnode"),
    { id: "gp", label: "Lock-in", driver: "linux-gpib", hostname: null, port: null, board: 0, pad: 5 },
  ];
  const options = (value) =>
    [...buildControl(hostField, value, ctx({ references: { hosts } })).el.querySelectorAll("option")].map(
      (option) => option.textContent,
    );

  it("sorts the hosts by name with their address, and leaves out the hosts whose sensors are found at runtime", () => {
    // In natural order: numbers by their value, case insensitive, ties by the name
    assert.deepEqual(options(null), [
      "Select …",
      "Bench 2 · [fd00::2]:1234",
      "bench 2 · 192.0.2.2:5025",
      "bench 10 · 192.0.2.10:5025",
      "h2 · dmm.lab",
      "Lock-in · board 0 · pad 5",
    ]);
  });

  it("keeps a runtime host that the value already names", () => {
    assert.deepEqual(options("tf").slice(-1), ["Stack · 192.0.2.60:4223"]);
    // Without a hostname: the name only
    assert.deepEqual(options("ln").slice(-1), ["Node"]);
  });
});

describe("config form: scalar widgets", () => {
  it("chooses the device of a new config, also without a uuid yet", () => {
    const chosen = [];
    const context = ctx({ devices: [], deviceSelects: new Set(), onDevice: (device) => chosen.push(device) });
    const control = buildControl(field("id", "uuid", { hint: "device-uuid" }), null, context);
    assert.equal(control.el.querySelector("select").value, "");
    assert.deepEqual(chosen, [null]);
  });

  it("reads text", () => {
    assert.equal(readOne(field("t", "text"), "a").value, "a");
    const required = readOne(field("t", "text"), "");
    assert.deepEqual([required.value, required.errors], ["", []]);
    assert.equal(readOne(field("t", "text", { nullable: true }), "").value, null);
    assert.equal(readOne(field("t", "text", { nullable: true, has_default: true, default: "" }), "").value, "");
    assert.equal(readOne(field("t", "text", { required: false }), null).value, undefined);
    // A text with a minimum length (a topic) must not be empty, not even blank
    for (const text of ["", "  "]) {
      const topic = readOne(field("topic", "text", { constraints: { minLength: 1 } }), text);
      assert.deepEqual(
        topic.errors.map((error) => error.message),
        ["This field is required"],
      );
    }
    // An optional text with an empty default (a unit) stays empty, so that the document does not change
    const unit = field("unit", "text", { required: false, has_default: true, default: "" });
    assert.equal(readOne(unit, "").value, "");
    assert.equal(readOne(field("description", "text"), "x", {}).input.tagName, "INPUT");
    assert.equal(
      buildControl(field("description", "text"), "x", ctx(), { topLevel: true }).el.querySelector("textarea").value,
      "x",
    );
  });

  it("parses integers and numbers", () => {
    const integer = readOne(field("i", "integer"), 5);
    assert.equal(integer.value, 5);
    assert.equal(integer.input.getAttribute("inputmode"), "numeric");
    type(integer.input, "1.5");
    const errors = [];
    assert.equal(integer.control.read(errors, ["i"]), "1.5");
    assert.equal(errors[0].message, "Not an integer");
    type(integer.input, "");
    assert.equal(integer.control.read([], ["i"]), "");
    const number = readOne(field("n", "number", { nullable: true }), "abc");
    assert.equal(number.errors[0].message, "Not a number");
    assert.equal(number.input.getAttribute("placeholder"), "none");
    type(number.input, " ");
    assert.equal(number.control.read([], ["n"]), null);
    type(number.input, "-2.5e1");
    assert.equal(number.control.read([], ["n"]), -25);
  });

  it("parses int-or-string, uuid and date-time", () => {
    assert.equal(readOne(field("h", "int-or-string"), "42").value, 42);
    assert.equal(readOne(field("h", "int-or-string"), "host").value, "host");
    assert.equal(readOne(field("u", "uuid"), NODE_ID).value, NODE_ID);
    assert.equal(readOne(field("u", "uuid"), "nope").errors[0].message, "Not a valid UUID");
    assert.equal(readOne(field("d", "datetime"), "2026-01-01T00:00:00Z").value, "2026-01-01T00:00:00Z");
    const bad = readOne(field("d", "datetime"), "yesterday");
    assert.equal(bad.errors[0].message, "Not a valid ISO 8601 date-time");
    assert.equal(bad.input.getAttribute("placeholder"), "2026-01-31T12:00:00Z");
  });

  it("reads checkboxes", () => {
    const box = readOne(field("c", "checkbox"), true);
    assert.equal(box.value, true);
    box.input.checked = false;
    assert.equal(box.control.read([], ["c"]), false);
    assert.equal(box.control.locate([]), box.control);
    box.control.invalid("Bad");
    assert.equal(box.input.getAttribute("aria-invalid"), "true");
    box.control.focus();
  });

  it("selects choices", () => {
    const desc = field("s", "select", { choices: [1, "two", { x: 1 }] });
    assert.deepEqual(readOne(desc, { x: 1 }).value, { x: 1 });
    const unknown = readOne(desc, "three");
    assert.equal(unknown.value, "three");
    assert.match(unknown.input.textContent, /"three" \(unknown\)/);
    const optional = readOne({ ...desc, nullable: true }, null);
    assert.equal(optional.input.options[0].textContent, "—");
    assert.equal(optional.value, null);
    assert.equal(readOne(desc, undefined).value, 1);
  });

  it("selects references by label", () => {
    const hosts = documentsOf("hosts");
    const desc = field("host", "reference", { reference: "hosts" });
    const control = readOne(desc, hosts[0].id, { references: { hosts } });
    assert.equal(control.value, hosts[0].id);
    assert.deepEqual(
      [...control.input.options].map((option) => option.textContent),
      // Sorted by name, without the Tinkerforge and LabNode hosts (see "config form: host references")
      [
        "Select …",
        ...["DMM lab 101", "Prologix GPIB"].map((label) => {
          const doc = hosts.find((item) => item.label === label);
          return `${label} · ${doc.hostname}:${doc.port}`;
        }),
      ],
    );
    select(control.input, "");
    const errors = [];
    control.control.read(errors, ["host"]);
    assert.equal(errors[0].message, "This field is required");
    const missing = readOne(desc, "deadbeef", {});
    assert.match(missing.input.textContent, /"deadbeef" \(unknown\)/);
    assert.equal(
      readOne({ ...desc, nullable: true }, null, { references: { hosts: [{ id: "x", label: "" }] } }).input.textContent,
      "— none —x",
    );
  });

  it("refuses whole numbers that would be rounded", () => {
    // The text stays as entered: the number would be another one
    const refused = (widget, text) => {
      const errors = [];
      const control = readOne(field("x", widget), undefined);
      type(control.input, text);
      return [control.control.read(errors, ["x"]), errors.map((error) => error.message.includes("too large"))];
    };
    const [exact, rounded] = ["9007199254740991", "9007199254740993"];
    for (const widget of ["integer", "int-or-string"]) {
      assert.deepEqual(refused(widget, exact), [Number(exact), []]);
      assert.deepEqual(refused(widget, `-${rounded}`), [`-${rounded}`, [true]]);
    }
    for (const json of [`[1, {"id": ${rounded}}]`, `["\\"", -${rounded}]`]) {
      assert.deepEqual(refused("json", json), [json, [true]]);
    }
    // A text and numbers that are no whole numbers
    assert.deepEqual(refused("json", `["\\" ${rounded}", 1.5e300, 0.12345678901234567890, ${exact}]`), [
      [`" ${rounded}`, 1.5e300, 0.12345678901234568, Number(exact)],
      [],
    ]);
  });

  it("parses JSON", () => {
    const json = readOne(field("args", "json", { type: "array", nullable: true }), [1, "a"]);
    assert.equal(json.input.value, '[1,"a"]');
    assert.deepEqual(json.value, [1, "a"]);
    type(json.input, "[1,");
    const errors = [];
    assert.equal(json.control.read(errors, ["args"]), "[1,");
    assert.match(errors[0].message, /^Invalid JSON: /);
    type(json.input, "");
    assert.equal(json.control.read([], ["args"]), null);
    assert.equal(readOne(field("args", "json"), undefined).input.value, "");
  });

  it("shows descriptions and marks invalid inputs", () => {
    const { control, input } = readOne(field("t", "text", { description: "Help" }), "a");
    assert.equal(control.el.lastChild.textContent, "Help");
    assert.equal(control.locate(["x"]), control);
    markControl(control, "Wrong");
    assert.equal(input.getAttribute("aria-invalid"), "true");
    assert.equal(control.el.querySelector(".field__error").textContent, "Wrong");
    clearMarks(control.el);
    assert.equal(input.hasAttribute("aria-invalid"), false);
    assert.equal(control.el.querySelector(".field__error"), null);
    control.focus();
  });
});

describe("config form: Kraken node", () => {
  const desc = collectionOf("hosts").form.fields.find((item) => item.name === "node_id");

  it("offers any node, the known nodes and other", () => {
    const { control, input, value } = readOne(desc, null, {
      nodeIds: [NODE_ID, NODE_ID, "00000000-0000-0000-0000-000000000000"],
    });
    assert.deepEqual(
      [...input.options].map((option) => option.value),
      ["", NODE_ID, "__other__"],
    );
    assert.equal(input.options[1].textContent, `a4777632 · ${NODE_ID}`);
    assert.equal(value, "00000000-0000-0000-0000-000000000000");
    const warning = control.el.querySelector(".warning-icon");
    const other = control.el.querySelector("input");
    const [selectBox, otherBox] = control.el.querySelectorAll(".config-node-field");
    // No UUID: the warning is shown inside the select
    assert.equal(warning.hidden, false);
    assert.equal(warning.parentElement, selectBox);
    assert.equal(otherBox.hidden, true);
    select(input, NODE_ID);
    assert.equal(warning.hidden, true);
    assert.equal(control.read([], ["node_id"]), NODE_ID);
    // "Other…" without a UUID: the warning moves into the UUID field until one is typed
    select(input, "__other__");
    assert.equal(otherBox.hidden, false);
    assert.equal(warning.hidden, false);
    assert.equal(warning.parentElement, otherBox);
    type(other, "nope");
    assert.equal(warning.hidden, true);
    const errors = [];
    control.read(errors, ["node_id"]);
    assert.equal(errors[0].message, "Not a valid UUID");
    control.invalid("Bad");
    assert.equal(other.getAttribute("aria-invalid"), "true");
    control.focus();
    type(other, " 11111111-2222-3333-4444-555555555555 ");
    assert.equal(control.read([], ["node_id"]), "11111111-2222-3333-4444-555555555555");
  });

  it("sorts the named nodes by name, numbers by value and case-insensitive, ties by the UUID, then the others", () => {
    const ids = [
      "10000000-0000-0000-0000-00000000000a",
      "20000000-0000-0000-0000-00000000000b",
      "30000000-0000-0000-0000-00000000000c",
      "40000000-0000-0000-0000-00000000000d",
      "50000000-0000-0000-0000-00000000000e",
      "f0000000-0000-0000-0000-00000000000f",
      "00000000-0000-0000-0000-0000000000aa",
      "e0000000-0000-0000-0000-0000000000bb",
    ];
    setKnownNodes([
      { node_id: ids[0], label: "Lab 10" },
      { node_id: ids[1], label: "bench" },
      { node_id: ids[2], label: "lab 2" },
      { node_id: ids[3], label: "Pi" },
      { node_id: ids[4], label: "Pi" },
      { node_id: ids[7], online: true }, // published its state, but no label
    ]);
    try {
      // Graph order, then a published node; the nodes without a label (f…, 0…, e…) come last, by UUID
      const { input } = readOne(desc, null, {
        nodeIds: [ids[5], ids[7], ids[4], ids[0], ids[6], ids[3], ids[2], ids[1]],
      });
      assert.deepEqual(
        [...input.options].map((option) => option.textContent.split(" · ")[0]),
        ["Any node", "bench", "lab 2", "Lab 10", "Pi", "Pi", "00000000", "e0000000", "f0000000", "Other…"],
      );
      assert.deepEqual(
        [...input.options].slice(1, -1).map((option) => option.value),
        [ids[1], ids[2], ids[0], ids[3], ids[4], ids[6], ids[7], ids[5]],
      );
    } finally {
      setKnownNodes([]);
    }
  });

  it("updates the nodes to choose from, keeping the chosen node", () => {
    const hosts = collectionOf("hosts");
    const second = "11111111-2222-3333-4444-555555555555";
    const options = (form) => [...form.el.querySelector("[name=node_id]").options].map((option) => option.value);
    const nodeOf = (form) => form.read().value.node_id;
    // A listed node that is no longer listed moves to "Other…", and back to the list once it is listed again
    const form = buildForm(hosts, { ...documentsOf("hosts")[0], node_id: NODE_ID }, { nodeIds: [NODE_ID] });
    const input = form.el.querySelector("[name=node_id]");
    form.setNodeIds([second]);
    assert.deepEqual(options(form), ["", second, "__other__"]);
    assert.equal(input.value, "__other__");
    assert.equal(nodeOf(form), NODE_ID);
    form.setNodeIds([NODE_ID.toUpperCase(), second]);
    assert.equal(input.value, NODE_ID.toUpperCase());
    assert.equal(form.el.querySelector(".config-node-field input").value, "");
    // "Any node" and an empty "Other…" are kept
    select(input, "");
    form.setNodeIds([second]);
    assert.equal(input.value, "");
    select(input, "__other__");
    form.setNodeIds([NODE_ID]);
    assert.equal(input.value, "__other__");
    assert.equal(form.el.querySelector(".config-node-field input").value, "");
    // A replaced control is no longer updated
    const replaced = form.replace("node_id", second);
    form.setNodeIds([second]);
    assert.equal(replaced.el.querySelector("select").value, second);
    assert.equal(input.options.length, 3, "the old select is not updated");
  });

  it("shows unknown nodes as other", () => {
    const { control, input, value } = readOne(desc, "11111111-2222-3333-4444-555555555555", {});
    assert.equal(input.value, "__other__");
    assert.equal(value, "11111111-2222-3333-4444-555555555555");
    control.invalid("Bad");
    assert.equal(control.el.querySelector("input").getAttribute("aria-invalid"), "true");
  });

  it("sends null for any node without a default", () => {
    assert.equal(readOne({ ...desc, has_default: false }, null).value, null);
    const { control, input } = readOne(desc, NODE_ID, { nodeIds: [NODE_ID] });
    control.invalid("Bad");
    assert.equal(input.getAttribute("aria-invalid"), "true");
  });
});

describe("config form: lists and keyed maps", () => {
  const tf = () => collectionOf("tinkerforge-sensors");

  it("adds, moves and removes list items", () => {
    let changes = 0;
    const form = buildForm(tf(), documentsOf("tinkerforge-sensors")[0], { onChange: () => changes++ });
    globalThis.document.body.append(form.el);
    const list = [...form.el.querySelectorAll(".config-group")].find((node) => node.textContent.includes("On connect"));
    click(list.querySelector(".config-add"));
    assert.equal(changes, 1);
    let items = list.querySelectorAll(".config-item");
    assert.equal(items.length, 2);
    assert.equal(globalThis.document.activeElement, items[1].querySelector("[name=function]"));
    type(items[1].querySelector("[name=function]"), "second");
    assert.equal(items[0].querySelector("[aria-label='Move function call up']").disabled, true);
    assert.equal(items[1].querySelector("[aria-label='Move function call down']").disabled, true);
    click(items[1].querySelector("[aria-label='Move function call up']"));
    assert.deepEqual(
      form.read().value.on_connect.map((call) => call.function),
      ["second", "set_moving_average_configuration"],
    );
    items = list.querySelectorAll(".config-item");
    click(items[0].querySelector("[aria-label='Move function call down']"));
    assert.deepEqual(
      form.read().value.on_connect.map((call) => call.function),
      ["set_moving_average_configuration", "second"],
    );
    click(list.querySelectorAll(".config-item")[0].querySelector("[aria-label='Remove function call']"));
    assert.deepEqual(form.read().value.on_connect, [{ function: "second", args: [], kwargs: {}, timeout: null }]);
    click(list.querySelector("[aria-label='Remove function call']"));
    assert.equal(list.querySelector(".config-items").hidden, true);
    form.el.remove();
  });

  it("adds map entries with the next free key and checks the keys", () => {
    const limits = {
      ...field("limits", "keyed-map"),
      values: { ...field(null, "fieldset", { title: "Limit" }), fields: [field("upper", "number")] },
    };
    const form = buildForm(fakeCollection([limits]), { limits: { 0: { upper: 1 }, 1: { upper: 2 } } });
    click(form.el.querySelector(".config-groups .config-add"));
    const keys = [...form.el.querySelectorAll("[name='limits.key']")];
    assert.deepEqual(
      keys.map((input) => input.value),
      ["0", "1", "2"],
    );
    type(keys[2], "0");
    type(keys[1], " ");
    const { value, errors } = form.read();
    assert.deepEqual(
      errors.map((error) => [error.path.join("."), error.message]),
      [
        ["limits.", "The key is required"],
        ["limits.0", "Duplicate key"],
        ["limits.0.upper", "This field is required"],
      ],
    );
    assert.deepEqual(Object.keys(value.limits), ["0", ""]);
    applyClientErrors(errors);
    assert.equal(keys[1].getAttribute("aria-invalid"), "true");
    assert.equal(keys[1].closest(".config-item").classList.contains("fieldset--invalid"), true);
    errors[0].control.focus();
    click(form.el.querySelector("[aria-label='Remove limit']"));
    assert.equal(form.el.querySelectorAll("[name='limits.key']").length, 2);
  });

  it("edits the channels by their sid and reads them as a list", () => {
    const form = buildForm(tf(), documentsOf("tinkerforge-sensors")[0]);
    const group = form.el.querySelector(".config-groups .config-group");
    assert.equal(group.querySelector("legend").textContent, "Channelschannels · list of channels, by sid");
    // The sid is the key of a channel, not one of its fields, and channels are not reordered
    assert.equal(group.querySelector("[name=sid], [aria-label='Move channel up']"), null);
    click(group.querySelector(".config-add"));
    const keys = [...form.el.querySelectorAll("[name='channels.key']")];
    assert.deepEqual(
      keys.map((input) => input.value),
      ["0", "1", "2"],
    );
    type(group.querySelectorAll("[name=topic]")[2], "sensors/new");
    type(group.querySelectorAll("[name=interval]")[2], "3");
    type(keys[2], "-11");
    let { value, errors } = form.read();
    assert.deepEqual(errors, []);
    assert.deepEqual(
      value.channels.map((channel) => [channel.sid, channel.topic]),
      [
        [0, "sensors/lab101/humidity"],
        [1, "sensors/lab101/temperature"],
        [-11, "sensors/new"],
      ],
    );
    // A sid is an integer and unique in the sensor
    type(keys[2], "01");
    type(keys[0], "x");
    ({ value, errors } = form.read());
    assert.deepEqual(
      errors.map((error) => [error.path.join("."), error.message]),
      [
        ["channels.0.sid", "The sid must be an integer"],
        ["channels.2.sid", "Duplicate sid"],
      ],
    );
    type(keys[2], "9007199254740993");
    ({ value, errors } = form.read());
    assert.match(errors[1].message, /^The number 9007199254740993 is too large/);
    assert.equal(value.channels[2].sid, "9007199254740993");
    type(keys[2], "01");
    ({ errors } = form.read());
    applyClientErrors(errors);
    assert.equal(keys[0].getAttribute("aria-invalid"), "true");
    assert.equal(keys[2].closest(".config-item").classList.contains("fieldset--invalid"), true);
    click(form.el.querySelector("[aria-label='Remove channel']"));
    // "01" is the sid 1
    assert.deepEqual(
      form.read().value.channels.map((channel) => channel.sid),
      [1, "01"],
    );
  });

  it("adds channels with negative sids if the sids must be negative", () => {
    const labnodes = collectionOf("labnode-sensors");
    const channels = labnodes.form.fields.find((item) => item.name === "channels");
    channels.items.fields.find((item) => item.name === "sid").constraints = { exclusiveMaximum: 0 };
    const form = buildForm(labnodes, { channels: [{ sid: -2, topic: "sensors/labnode", interval: 1, timeout: 1 }] });
    const add = form.el.querySelector(".config-groups .config-add");
    click(add);
    click(add);
    assert.deepEqual(
      [...form.el.querySelectorAll("[name='channels.key']")].map((input) => input.value),
      ["-2", "-1", "-3"],
    );
  });

  it("renders channels that are no list of objects with a sid", () => {
    const read = (channels) => buildForm(tf(), { ...documentsOf("tinkerforge-sensors")[0], channels }).read();
    // Only possible in an invalid document: the entries are shown, without a sid if they have none
    const { value, errors } = read(["broken", { topic: "sensors/t", interval: 1 }]);
    assert.deepEqual(
      value.channels.map((channel) => [channel.sid, channel.topic]),
      [
        ["", ""],
        ["", "sensors/t"],
      ],
    );
    assert.equal(errors.filter((error) => error.message === "The sid must be an integer").length, 2);
    assert.deepEqual(read("broken").value.channels, []);
  });

  describe("channel names", () => {
    const TEMPERATURE = {
      name: "Temperature Bricklet 2.0",
      channels: [
        { sid: 0, name: "get_temperature" },
        { sid: 2, name: "" },
        { sid: 3, name: "HUMIDITY" },
      ],
    };
    const named = (channels, extra = {}) =>
      buildForm(tf(), documentsOf("tinkerforge-sensors")[0], { channelNames: true, channels, ...extra });
    const options = (el) => [...el.options].map((option) => option.textContent);
    const note = (form) => form.el.querySelector(".config-channel-note").textContent;
    const sids = (form) => form.read().value.channels.map((channel) => channel.sid);

    it("chooses the channels by name while the device type is known", () => {
      const form = named(TEMPERATURE);
      globalThis.document.body.append(form.el);
      const [first, second] = form.el.querySelectorAll("[name='channels.channel']");
      assert.equal(note(form), "The channels of the Temperature Bricklet 2.0.");
      // A sid the device type does not list stays selectable
      assert.deepEqual(options(first), ["get_temperature (0)", "(2)", "HUMIDITY (3)", "Other…"]);
      assert.deepEqual(options(second), ["get_temperature (0)", "(2)", "HUMIDITY (3)", "(1)", "Other…"]);
      assert.deepEqual([first.value, second.value], ["0", "1"]);
      const label = first.closest(".field").querySelector("label");
      assert.equal(label.htmlFor, first.id);
      assert.equal(first.closest(".field").querySelector(".config-node-field").hidden, true);
      assert.equal(first.title, "get_temperature (0)");
      assert.ok(first.closest(".field").classList.contains("config-span-2"));
      // Choosing a channel changes the key
      select(second, "3");
      assert.deepEqual(sids(form), [0, 3]);
      // "Other…" shows the sid to enter another one
      select(second, "__other__");
      const input = second.closest(".field").querySelector("[name='channels.key']");
      assert.equal(input.closest(".config-node-field").hidden, false);
      assert.equal(second.closest(".field").querySelector("label").htmlFor, input.id);
      type(input, "7");
      assert.deepEqual(sids(form), [0, 7]);
      // A new entry gets the first unused channel
      click(form.el.querySelector(".config-groups .config-add"));
      const third = form.el.querySelectorAll("[name='channels.channel']")[2];
      assert.equal(third.value, "2");
      assert.equal(globalThis.document.activeElement, third);
      form.el.remove();
    });

    it("updates the channels live, keeping the keys", () => {
      const form = named(null);
      globalThis.document.body.append(form.el);
      const [first, second] = form.el.querySelectorAll("[name='channels.channel']");
      const [key] = form.el.querySelectorAll("[name='channels.key']");
      // Without a known type, the sids are entered
      assert.equal(note(form), "The channels are named while the device is online.");
      assert.equal([first.hidden, key.closest(".config-node-field").hidden].join(), "true,false");
      assert.equal(first.closest(".field").querySelector("label").htmlFor, key.id);
      type(key, "3");
      form.setChannels(TEMPERATURE);
      assert.equal([first.hidden, first.value, key.closest(".config-node-field").hidden].join(), "false,3,true");
      assert.deepEqual(options(second), ["get_temperature (0)", "(2)", "HUMIDITY (3)", "(1)", "Other…"]);
      // A sid being entered in "Other…" stays there, unless the type lists it
      select(second, "__other__");
      form.setChannels({ ...TEMPERATURE });
      assert.equal(second.value, "__other__");
      assert.deepEqual(options(second), ["get_temperature (0)", "(2)", "HUMIDITY (3)", "Other…"]);
      type(second.closest(".field").querySelector("[name='channels.key']"), "0");
      form.setChannels({ ...TEMPERATURE });
      assert.equal(second.value, "0");
      // An empty key in "Other…"
      select(second, "__other__");
      type(second.closest(".field").querySelector("[name='channels.key']"), "");
      form.setChannels({ ...TEMPERATURE, channels: [{ sid: 0, name: "TEMPERATURE" }] });
      assert.equal(second.value, "__other__");
      // A device type without channels: the sids are entered
      form.setChannels({ name: "ESP32 Brick", channels: [] });
      assert.equal(note(form), "The device library lists no channels of the ESP32 Brick: enter the sids.");
      assert.equal(first.hidden, true);
      assert.deepEqual(sids(form), [3, ""]);
      // A new entry gets the next integer, entries and replaced maps are forgotten
      click(form.el.querySelector(".config-groups .config-add"));
      assert.equal(globalThis.document.activeElement, form.el.querySelectorAll("[name='channels.key']")[2]);
      click(form.el.querySelector("[aria-label='Remove channel']"));
      form.replace("channels", [{ ...documentsOf("tinkerforge-sensors")[0].channels[0], sid: 5 }]);
      form.setChannels(TEMPERATURE);
      form.setChannels(TEMPERATURE); // no change
      assert.deepEqual(options(form.el.querySelector("[name='channels.channel']")).at(-2), "(5)");
      form.el.remove();
    });

    it("marks and focuses the visible key", () => {
      const form = named(TEMPERATURE);
      globalThis.document.body.append(form.el);
      const [, second] = form.el.querySelectorAll("[name='channels.key']");
      type(second, "0"); // a duplicate, entered in the hidden input
      const { errors } = form.read();
      const duplicate = errors.find((error) => error.message === "Duplicate sid");
      applyClientErrors([duplicate]);
      duplicate.control.focus();
      assert.equal(globalThis.document.activeElement.name, "channels.channel");
      assert.equal(globalThis.document.activeElement.getAttribute("aria-invalid"), "true");
      select(form.el.querySelectorAll("[name='channels.channel']")[1], "__other__");
      duplicate.control.focus();
      assert.equal(globalThis.document.activeElement, second);
      form.el.remove();
    });

    it("names only the channels of a sensor whose device tells its type", () => {
      const form = buildForm(tf(), documentsOf("tinkerforge-sensors")[0], { channels: TEMPERATURE });
      assert.equal(form.el.querySelector("[name='channels.channel'], .config-channel-note"), null);
    });
  });

  describe("function names", () => {
    const SIGNATURE = "(moving_average_length_humidity: int = 5, moving_average_length_temperature: int = 5)";
    const HUMIDITY = {
      name: "Humidity Bricklet 2.0",
      channels: [],
      functions: [
        { name: "reset", signature: "()" },
        { name: "set_moving_average_configuration", signature: SIGNATURE },
      ],
    };
    const named = (type, extra = {}) =>
      buildForm(tf(), documentsOf("tinkerforge-sensors")[0], { channelNames: true, channels: type, ...extra });
    const options = (el) => [...el.options].map((option) => option.textContent);
    const note = (form) => form.el.querySelector(".config-function-note").textContent;
    const fieldOf = (el) => el.closest(".field");
    const signatureOf = (el) => fieldOf(el).querySelector(".config-signature");
    const calls = (form) => form.read().value.on_connect.map((call) => call.function);

    it("chooses the functions by name while the device type is known", () => {
      const form = named(HUMIDITY);
      globalThis.document.body.append(form.el);
      const [choice] = form.el.querySelectorAll("[name='function.choice']");
      const [input] = form.el.querySelectorAll("[name=function]");
      assert.equal(note(form), "The functions of the Humidity Bricklet 2.0.");
      assert.deepEqual(options(choice), ["reset", "set_moving_average_configuration", "Other…"]);
      assert.equal(choice.value, "set_moving_average_configuration");
      assert.equal(input.closest(".config-node-field").hidden, true);
      assert.equal(fieldOf(choice).querySelector("label").htmlFor, choice.id);
      assert.ok(fieldOf(choice).classList.contains("config-span-2"));
      // The parameters of the chosen function
      assert.equal(signatureOf(choice).textContent, `set_moving_average_configuration${SIGNATURE}`);
      assert.equal(signatureOf(choice).hidden, false);
      select(choice, "reset");
      assert.deepEqual(calls(form), ["reset"]);
      assert.equal(signatureOf(choice).textContent, "reset()");
      // "Other…" shows the name to enter another one, its parameters while it is listed
      select(choice, "__other__");
      assert.equal(input.closest(".config-node-field").hidden, false);
      assert.equal(fieldOf(choice).querySelector("label").htmlFor, input.id);
      type(input, "write");
      assert.equal(signatureOf(choice).hidden, true);
      assert.deepEqual(calls(form), ["write"]);
      // A new call: "Select …" until a function is chosen, which is required
      click(form.el.querySelector(".config-groups .config-group:last-child .config-add"));
      const second = form.el.querySelectorAll("[name='function.choice']")[1];
      assert.equal(globalThis.document.activeElement, second);
      assert.deepEqual(options(second), ["Select …", "reset", "set_moving_average_configuration", "Other…"]);
      assert.equal(signatureOf(second).hidden, true);
      assert.ok(form.read().errors.some((error) => error.message === "This field is required"));
      select(second, "reset");
      assert.deepEqual(calls(form), ["write", "reset"]);
      form.el.remove();
    });

    it("updates the functions live, keeping the names", () => {
      const form = named(null);
      globalThis.document.body.append(form.el);
      const [choice] = form.el.querySelectorAll("[name='function.choice']");
      const [input] = form.el.querySelectorAll("[name=function]");
      // Without a known type, the names are entered
      assert.equal(note(form), "The functions are listed while the device is online.");
      assert.equal([choice.hidden, input.closest(".config-node-field").hidden].join(), "true,false");
      assert.equal(fieldOf(choice).querySelector("label").htmlFor, input.id);
      assert.equal(signatureOf(choice).hidden, true);
      // A new call focuses the name
      click(form.el.querySelector(".config-groups .config-group:last-child .config-add"));
      assert.equal(globalThis.document.activeElement, form.el.querySelectorAll("[name=function]")[1]);
      click(form.el.querySelectorAll("[aria-label='Remove function call']")[1]);
      form.setChannels(HUMIDITY);
      assert.equal([choice.hidden, choice.value].join(), "false,set_moving_average_configuration");
      assert.equal(signatureOf(choice).hidden, false);
      // A name the device type does not list stays selectable, unless it is being entered in "Other…"
      select(choice, "__other__");
      type(input, "write");
      form.setChannels({ ...HUMIDITY });
      assert.equal(choice.value, "__other__");
      assert.deepEqual(options(choice), ["reset", "set_moving_average_configuration", "Other…"]);
      form.setChannels(null);
      form.setChannels({ ...HUMIDITY });
      assert.equal(choice.value, "write");
      assert.deepEqual(options(choice), ["reset", "set_moving_average_configuration", "write", "Other…"]);
      // An empty name in "Other…" stays there
      select(choice, "__other__");
      type(input, "");
      form.setChannels({ ...HUMIDITY });
      assert.equal(choice.value, "__other__");
      // A device type without functions (or from an older server): the names are entered
      form.setChannels({ name: "ESP32 Brick", channels: [] });
      assert.equal(note(form), "The device library lists no functions of the ESP32 Brick: enter the names.");
      assert.equal(choice.hidden, true);
      assert.equal(signatureOf(choice).hidden, true);
      form.el.remove();
    });

    it("marks and focuses the visible name", () => {
      const form = named(HUMIDITY);
      globalThis.document.body.append(form.el);
      const [choice] = form.el.querySelectorAll("[name='function.choice']");
      const control = form.locate(["on_connect", 0, "function"]);
      control.invalid("Unknown function");
      control.focus();
      assert.equal(globalThis.document.activeElement, choice);
      assert.equal(choice.getAttribute("aria-invalid"), "true");
      select(choice, "__other__");
      control.focus();
      assert.equal(globalThis.document.activeElement.name, "function");
      form.el.remove();
    });

    it("saves the arguments of new calls as kwargs only", () => {
      const doc = { ...documentsOf("tinkerforge-sensors")[0], on_connect: [] };
      const form = buildForm(tf(), doc, { channelNames: true, channels: HUMIDITY });
      click(form.el.querySelector(".config-groups .config-group:last-child .config-add"));
      assert.equal(form.el.querySelector("[name=args]"), null);
      select(form.el.querySelector("[name='function.choice']"), "reset");
      type(form.el.querySelector("[name=kwargs]"), '{"response_expected": true}');
      const { value, errors } = form.read();
      assert.deepEqual(errors, []);
      assert.deepEqual(value.on_connect, [{ function: "reset", kwargs: { response_expected: true }, timeout: null }]);
    });

    it("shows stored args until they are moved to the kwargs", () => {
      const form = named(HUMIDITY);
      const args = form.el.querySelector("[name=args]");
      const messages = () => form.read().errors.map((error) => error.message);
      assert.equal(args.value, "[5,5]");
      assert.deepEqual(messages(), ["Move the arguments to kwargs and empty this field"]);
      type(args, "[5");
      assert.match(messages().join(), /^Invalid JSON/);
      for (const empty of ["", "[]", "null"]) {
        type(args, empty);
        assert.deepEqual(messages(), []);
        assert.deepEqual(form.read().value.on_connect, [
          { function: "set_moving_average_configuration", kwargs: {}, timeout: 1 },
        ]);
      }
    });

    it("hides stored args without arguments", () => {
      for (const args of [[], null, undefined]) {
        const doc = { ...documentsOf("tinkerforge-sensors")[0], on_connect: [{ function: "reset", args, timeout: 1 }] };
        const form = buildForm(tf(), doc, { channelNames: true, channels: HUMIDITY });
        assert.equal(form.el.querySelector("[name=args]"), null);
      }
    });

    it("keeps the args of the calls of a generic sensor", () => {
      const doc = documentsOf("generic-sensors")[0];
      const { value, errors } = buildForm(collectionOf("generic-sensors"), doc).read();
      assert.deepEqual(errors, []);
      assert.deepEqual(value.on_connect, doc.on_connect);
    });

    it("lists the functions only of the sensors whose channels are named", () => {
      const form = buildForm(tf(), documentsOf("tinkerforge-sensors")[0], { channels: HUMIDITY });
      assert.equal(form.el.querySelector("[name='function.choice'], .config-function-note"), null);
    });
  });

  it("supports lists of scalars and nullable composites", () => {
    const tags = { ...field("tags", "list", { nullable: true }), items: field(null, "integer", { title: "Number" }) };
    const map = { ...field("extra", "keyed-map", { nullable: true }), values: field(null, "text", { title: "Value" }) };
    const nested = { ...field("nested", "fieldset", { nullable: true }), fields: [field("a", "text")] };
    const collection = fakeCollection([tags, map, nested]);
    const form = buildForm(collection, { tags: [1, "x"], extra: null, nested: null });
    const { value, errors } = form.read();
    assert.deepEqual(value, { tags: [1, "x"], extra: null, nested: null });
    assert.deepEqual(
      errors.map((error) => error.path),
      [["tags", 1]],
    );
    const toggles = form.el.querySelectorAll(".config-legend__toggle input");
    assert.equal(toggles.length, 3);
    for (const toggle of toggles) {
      toggle.checked = true;
      toggle.dispatchEvent(new Event("change"));
    }
    assert.deepEqual(form.read().value, { tags: [1, "x"], extra: {}, nested: { a: "" } });
    assert.equal(form.locate(["nested"]).el.tagName, "FIELDSET");
    assert.deepEqual(buildForm(collection, { tags: "bad", extra: "bad", nested: "bad" }).read().value, {
      tags: [],
      extra: {},
      nested: { a: "" },
    });
    assert.deepEqual(buildForm(collection, { tags: null }).read().value, { tags: null, extra: null, nested: null });
  });
});

describe("config form: error mapping", () => {
  it("cleans locations", () => {
    assert.equal(locText(["on_connect", "list[FunctionCall]", 0, "timeout"]), "on_connect.0.timeout");
    assert.equal(locText(["hostname", "int"]), "hostname");
    assert.equal(locText(["board", "constrained-str"]), "board");
    assert.equal(locText(["int"]), "int");
    assert.equal(locText([]), "document");
  });

  it("drops the errors of the list[None] alternative", () => {
    const details = [
      { type: "greater_than_equal", loc: ["on_connect", "list[FunctionCall]", 0, "timeout"], msg: "m" },
      { type: "none_required", loc: ["on_connect", "list[none]", 0], msg: "Input should be None" },
      { type: "greater_than_equal", loc: ["uid"], msg: "m" },
    ];
    assert.equal(relevantErrors(details).length, 2);
    const only = details.filter((error) => error.loc.includes("list[none]"));
    assert.equal(relevantErrors(only).length, 1);
    assert.deepEqual(relevantErrors(null), []);
    assert.deepEqual(relevantErrors([null, { loc: "x" }]), []);
  });

  it("shortens messages", () => {
    assert.equal(fieldMessage({ type: "greater_than_equal", msg: "m", ctx: { ge: 0 } }), "Must be ≥ 0");
    assert.equal(fieldMessage({ type: "greater_than", msg: "m", ctx: { gt: 0 } }), "Must be > 0");
    assert.equal(fieldMessage({ type: "less_than_equal", msg: "m", ctx: { le: 1 } }), "Must be ≤ 1");
    assert.equal(fieldMessage({ type: "less_than", msg: "m", ctx: { lt: 1 } }), "Must be < 1");
    assert.equal(fieldMessage({ type: "missing", msg: "m" }), "This field is required");
    assert.equal(fieldMessage({ type: "greater_than", msg: "m" }), "m");
    assert.equal(fieldMessage({ type: "other", msg: "m" }), "m");
  });

  it("maps the Tinkerforge errors to the channel and the function call", () => {
    const form = buildForm(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors")[0]);
    const entries = applyErrors(form, data().errors["tinkerforge-sensors"].details);
    assert.deepEqual(
      entries.map((entry) => entry.path),
      ["channels.1.interval", "on_connect.0.timeout"],
    );
    const invalid = [...form.el.querySelectorAll("[aria-invalid=true]")].map((input) => input.name);
    assert.deepEqual(invalid, ["interval", "timeout"]);
    const items = form.el.querySelectorAll(".config-item");
    assert.deepEqual(
      [...items].map((item) => item.classList.contains("fieldset--invalid")),
      [false, true, true],
    );
    assert.equal(items[1].querySelector(".field__error").textContent, "Must be ≥ 0");
  });

  it("maps union errors of the host to one field", () => {
    const form = buildForm(collectionOf("hosts"), documentsOf("hosts")[0]);
    const entries = applyErrors(form, data().errors.hosts.details);
    assert.deepEqual(
      entries.map((entry) => entry.path),
      ["port", "board", "board", "sad"],
    );
    const board = form.el.querySelector("[name=board]").closest(".field");
    assert.equal(board.querySelectorAll(".field__error").length, 1);
    assert.match(board.querySelector(".field__error").textContent, /valid integer.* or Input should be a valid string/);
    assert.equal(
      form.el.querySelector("[name=port]").closest(".field").querySelector(".field__error").textContent,
      "Must be ≥ 1",
    );
  });

  it("maps errors of nested objects, list items and unknown locations", () => {
    const form = buildForm(collectionOf("generic-sensors"), documentsOf("generic-sensors")[0]);
    const entries = applyErrors(form, [
      ...data().errors["generic-sensors"].details,
      { type: "x", loc: ["on_connect", "list[FunctionCall]", 1], msg: "Item" },
      { type: "x", loc: ["on_connect", "list[FunctionCall]", 5, "function"], msg: "No item" },
      { type: "x", loc: ["on_read", "x", "y"], msg: "Deep" },
      { type: "x", loc: ["on_read", "unknown"], msg: "Object" },
      { type: "x", loc: [], msg: "Root" },
      { type: "x", loc: ["unknown"], msg: "Unknown" },
      { type: "x", loc: ["on_connect", "list[FunctionCall]", 1, "unknown"], msg: "Item field" },
    ]);
    assert.deepEqual(
      entries.map((entry) => Boolean(entry.control)),
      [true, true, true, true, true, true, false, false, true],
    );
    const onRead = form.locate(["on_read"]);
    assert.equal(onRead.el.classList.contains("fieldset--invalid"), true);
    assert.equal(onRead.el.querySelector(".config-group-error").textContent, "Deep or Object");
    const second = form.locate(["on_connect", 1]).el;
    assert.equal(second.querySelector(".config-group-error").textContent, "Item or Item field");
    entries[3].control.focus();
    entries[2].control.focus();
    form.locate(["on_connect", 0]).focus();
    form.locate(["on_connect"]).focus();
    form.locate(["on_read"]).focus();
    assert.equal(form.locate(["on_connect", "list[FunctionCall]"]), form.locate(["on_connect"]));
    clearMarks(form.el);
    assert.equal(form.el.querySelector(".fieldset--invalid, .field__error, [aria-invalid]"), null);
  });

  it("maps errors of keyed map entries", () => {
    const limits = {
      ...field("limits", "keyed-map"),
      values: { ...field(null, "fieldset", { title: "Limit" }), fields: [field("upper", "number")] },
    };
    const form = buildForm(fakeCollection([limits]), { limits: { low: { upper: 1 } } });
    const entries = applyErrors(form, [
      { type: "x", loc: ["limits", "low", "upper"], msg: "Field" },
      { type: "x", loc: ["limits", "low"], msg: "Entry" },
      { type: "x", loc: ["limits", "high", "x"], msg: "Map" },
    ]);
    assert.equal(entries.length, 3);
    assert.equal(form.el.querySelector("[name=upper]").getAttribute("aria-invalid"), "true");
    assert.equal(form.el.querySelector(".config-item .config-group-error").textContent, "Entry");
    assert.equal(form.locate(["limits"]).el.querySelector(":scope > .config-group-error").textContent, "Map");
  });

  it("maps errors of channels by their position, also those of the sid", () => {
    const form = buildForm(collectionOf("labnode-sensors"), documentsOf("labnode-sensors")[1]);
    const [invalid] = documentsOf("labnode-sensors")[1]._invalid;
    assert.deepEqual(invalid.loc, ["channels", 0, "interval"]);
    const entries = applyErrors(form, [
      invalid,
      { type: "x", loc: ["channels", 0], msg: "Entry" },
      { type: "x", loc: ["channels", 0, "sid"], msg: "Sid" },
      { type: "x", loc: ["channels", 9, "x"], msg: "List" },
      { type: "value_error", loc: ["channels"], msg: "Two channels share the topic" },
    ]);
    assert.equal(entries.length, 5);
    assert.equal(form.el.querySelector("[name=interval]").getAttribute("aria-invalid"), "true");
    assert.equal(form.el.querySelector(".config-item .config-group-error").textContent, "Entry");
    const key = form.el.querySelector("[name='channels.key']");
    assert.equal(key.closest(".field").querySelector(".field__error").textContent, "Sid");
    assert.equal(
      form.locate(["channels"]).el.querySelector(":scope > .config-group-error").textContent,
      "List or Two channels share the topic",
    );
  });

  it("maps errors inside lists of scalars", () => {
    const collection = fakeCollection([
      { ...field("tags", "list"), items: field(null, "integer", { title: "Number" }) },
    ]);
    const form = buildForm(collection, { tags: [1, 2] });
    applyErrors(form, [{ type: "x", loc: ["tags", 1], msg: "Bad" }]);
    assert.equal(
      form.el.querySelectorAll(".config-item")[1].querySelector("input").getAttribute("aria-invalid"),
      "true",
    );
    assert.equal(form.locate(["tags", 1, "deeper"]), form.locate(["tags", 1]));
  });
});

describe("config form: database section", () => {
  const note = (control) => control.el.querySelector(".config-group__note");

  it("comes after the checkboxes of its channel", () => {
    const flag = { ...DATABASE.fields[0], name: "flag", title: "Flag" };
    const name = { ...DATABASE.fields[1], name: "name", title: "Name" };
    const channel = { ...DATABASE, name: "channel", title: "Channel", fields: [DATABASE, flag, name] };
    const control = buildControl(channel, undefined, ctx({ dataDb: DATA_DB_AVAILABLE }));
    const names = [...control.el.querySelectorAll("input")].map((input) => input.name);
    assert.deepEqual(names, ["name", "flag", "enabled", "label"], "its checkbox first");
  });

  it("is always set, and only sent if it was edited, then with a label", () => {
    const control = buildControl(DATABASE, undefined, ctx({ dataDb: DATA_DB_AVAILABLE }));
    assert.equal(control.el.disabled, false);
    assert.equal(control.el.querySelector("legend input"), null);
    assert.equal(note(control), null);
    assert.equal(control.el.querySelector(".config-field__label").textContent.includes("optional"), false);
    // "Store data in database" comes first, left of the label
    assert.ok(control.el.classList.contains("config-group--data-db"));
    assert.ok(control.el.querySelector(".form-grid").firstElementChild.classList.contains("config-field--checkbox"));
    // Unchanged: left out, the row is kept as it is
    const errors = [];
    assert.equal(control.read(errors, ["database"]), undefined);
    assert.deepEqual(errors, []);
    // Edited without a label: an error
    const checkbox = control.el.querySelector("input[type=checkbox]");
    checkbox.checked = true;
    assert.deepEqual(control.read(errors, ["database"]), { enabled: true, label: "" });
    assert.deepEqual(
      errors.map((error) => error.path),
      [["database", "label"]],
    );
    const label = control.el.querySelector("input[type=text]");
    label.value = "Lab temperature";
    assert.deepEqual(control.read([], ["database"]), { enabled: true, label: "Lab temperature" });
    const stored = buildControl(
      DATABASE,
      { enabled: true, label: "Lab temperature" },
      ctx({ dataDb: DATA_DB_AVAILABLE }),
    );
    assert.equal(stored.read([], ["database"]), undefined);
    stored.el.querySelector("input[type=checkbox]").checked = false;
    assert.deepEqual(stored.read([], ["database"]), { enabled: false, label: "Lab temperature" });
  });

  it("is greyed out and left out while the sensor data database is unavailable", () => {
    const unset = buildControl(DATABASE, undefined, ctx({ dataDb: UNCONFIGURED }));
    assert.equal(unset.el.disabled, true);
    assert.ok(unset.el.classList.contains("config-group--unavailable"));
    assert.equal(
      note(unset).textContent,
      "No sensor data database is configured. An admin can set its host on the admin settings page.",
    );
    assert.equal(note(unset).querySelector("a"), null);
    assert.equal(unset.read([], ["database"]), undefined);
    // Admins get a link to the settings page
    const linked = note(
      buildControl(DATABASE, undefined, ctx({ dataDb: UNCONFIGURED, settingsUrl: "/admin/settings/" })),
    );
    assert.equal(linked.textContent, "No sensor data database is configured. Set its host on the admin settings page.");
    assert.equal(linked.querySelector("a").getAttribute("href"), "/admin/settings/");
    assert.equal(linked.querySelector("a").textContent, "admin settings page");
    const unreachable = buildControl(DATABASE, undefined, ctx({ dataDb: UNREACHABLE }));
    assert.equal(
      note(unreachable).textContent,
      "The sensor data database is unavailable (OperationalError: connection refused). The database " +
        "settings cannot be changed now.",
    );
    assert.equal(
      note(buildControl(DATABASE, undefined, ctx({ dataDb: { ...UNREACHABLE, reason: null } }))).textContent,
      "The sensor data database is unavailable. The database settings cannot be changed now.",
    );
  });

  it("is editable by default and greys out only the database section", () => {
    const other = buildControl({ ...DATABASE, name: "other" }, undefined, ctx({ dataDb: UNCONFIGURED }));
    assert.equal(other.el.disabled, false);
    const form = buildForm({ slug: "things", unique_fields: [], form: { fields: [DATABASE] } }, null);
    assert.equal(form.el.querySelector("fieldset.config-group").disabled, false);
    const greyed = buildForm(
      { slug: "things", unique_fields: [], form: { fields: [DATABASE] } },
      { database: { enabled: true, label: "T" }, _data_db: UNREACHABLE },
      { dataDb: UNREACHABLE },
    );
    assert.deepEqual(greyed.read().value, {});
  });

  it("is locked and unlocked in place", () => {
    const collection = { slug: "things", unique_fields: [], form: { fields: [DATABASE] } };
    const form = buildForm(collection, { database: { enabled: true, label: "T" } });
    const section = () => form.el.querySelector("fieldset.config-group");
    form.setDataDb({ ...UNREACHABLE, text: "Locked." });
    assert.equal(section().disabled, true);
    assert.equal(section().querySelector(".config-group__note").textContent, "Locked.");
    assert.deepEqual(form.read().value, {});
    form.setDataDb(DATA_DB_AVAILABLE);
    assert.equal(section().disabled, false);
    assert.equal(section().querySelector(".config-group__note"), null);
    assert.equal(section().querySelector("input[type=text]").value, "T", "kept");
    section().querySelector("input[type=checkbox]").checked = false;
    assert.deepEqual(form.read().value, { database: { enabled: false, label: "T" } });
    // A replaced section is forgotten, the new one is updated
    form.replace("database", { enabled: false, label: "U" });
    form.setDataDb(UNCONFIGURED);
    assert.equal(form.el.querySelectorAll("fieldset.config-group").length, 1);
    assert.equal(section().disabled, true);
  });

  it("finds the database section in a descriptor", () => {
    assert.equal(
      hasDataDbField({
        fields: [{ name: "channels", widget: "list", items: { widget: "fieldset", fields: [DATABASE] } }],
      }),
      true,
    );
    assert.equal(
      hasDataDbField({
        fields: [
          { name: "list", widget: "list", items: { widget: "fieldset", fields: [] } },
          { name: "database", widget: "text" },
        ],
      }),
      false,
    );
  });

  it("leaves out the sections of a document and copies them from another version", () => {
    const doc = {
      label: "S",
      channels: [{ sid: 0, unit: "K", database: { enabled: false, label: "T" } }, { sid: 1, unit: "V" }, "invalid"],
    };
    const bare = withoutDataDb(doc);
    assert.deepEqual(bare, { label: "S", channels: [{ sid: 0, unit: "K" }, { sid: 1, unit: "V" }, "invalid"] });
    assert.equal(doc.channels[0].database.label, "T", "not changed");
    assert.deepEqual(withoutDataDb({ label: "Host" }), { label: "Host" });
    assert.deepEqual(copyDataDb(bare, doc), doc);
    // Sections that are undefined (unchanged in the form) are not copied
    assert.deepEqual(copyDataDb(bare, { channels: [{ sid: 0, database: undefined }] }), bare);
    assert.deepEqual(copyDataDb(bare, null), bare);
  });

  it("keeps the sections of the current version for a newer one without them", () => {
    const current = {
      label: "S",
      channels: [{ sid: 0, unit: "K", database: { enabled: true, label: "T" } }, { sid: 1, unit: "V" }, "invalid"],
      _data_db: DATA_DB_AVAILABLE,
    };
    // The channels are matched by their sid, wherever they are in the list
    const theirs = {
      label: "S2",
      channels: [
        { sid: 1, unit: "A" },
        { sid: 2, unit: "B" },
        { sid: 0, unit: "C" },
      ],
    };
    assert.deepEqual(keepDataDb(theirs, current), {
      label: "S2",
      channels: [
        { sid: 1, unit: "A" },
        { sid: 2, unit: "B" },
        { sid: 0, unit: "C", database: { enabled: true, label: "T" } },
      ],
      _data_db: DATA_DB_AVAILABLE,
    });
    // Read while the sensor data database was unavailable
    assert.deepEqual(keepDataDb({ label: "S3", _data_db: UNREACHABLE }, { label: "S", _data_db: DATA_DB_AVAILABLE }), {
      label: "S3",
      _data_db: DATA_DB_AVAILABLE,
    });
    assert.deepEqual(keepDataDb({ label: "S4", channels: "invalid" }, current).channels, "invalid");
    // A current version whose channels are no list has no sections to keep
    const broken = { label: "S", channels: "invalid", _data_db: DATA_DB_AVAILABLE };
    assert.deepEqual(keepDataDb(theirs, broken).channels, theirs.channels);
    // Newer versions with the sections, and documents without channels, are kept as they are
    const fresh = { label: "S5", _data_db: DATA_DB_AVAILABLE };
    assert.equal(keepDataDb(fresh, current), fresh);
    assert.equal(keepDataDb(theirs, { label: "Host" }), theirs);
    assert.equal(keepDataDb(theirs, null), theirs);
  });
});
