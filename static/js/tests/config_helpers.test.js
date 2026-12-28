import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { listColumns, nodeCell } from "../config/columns.js";
import { addressText } from "../lib/format.js";
import {
  editableFields,
  findCollection,
  hasHint,
  humanize,
  initialValue,
  isComposite,
  readOnlyFields,
  referencedSlugs,
} from "../config/descriptors.js";
import { constraintText, formatNumber, hintParts, typeLabel } from "../config/hints.js";
import {
  UNASSIGNED_WARNING,
  ZERO_UUID,
  hostText,
  isUnassigned,
  knownNode,
  knownNodeIds,
  krakenNodeIds,
  loadKnownNodes,
  nodeDisplay,
  onlineText,
  setKnownNodes,
} from "../config/nodes.js";
import {
  fieldTitle,
  fieldsetSub,
  isTinkerforgeUid,
  listLabels,
  liveHint,
  mapLabels,
  uidBase58,
} from "../config/present.js";
import { collectionUrl } from "../config/urls.js";
import { HOST_ID, NODE_ID, collectionOf, data, documentsOf, fakeCollection, field, schema } from "./config_fixtures.js";
import { fakeFetch, jsonResponse } from "./helpers.js";

// What node a4777632 published about itself (GET /api/live/devices/, nodes)
const LAB1 = {
  node_id: NODE_ID,
  online: true,
  label: "Lab 1",
  hostname: "lab1-pi",
  address: "192.168.1.23",
  version: "5.1.0",
  started: 1700000000,
};

const text = (node) => (typeof node === "string" ? node : node.textContent);

describe("config descriptors", () => {
  it("finds collections", () => {
    assert.equal(findCollection(schema(), "hosts").collection, "SensorHost");
    assert.throws(() => findCollection(schema(), "nope"), /Unknown collection nope/);
  });

  it("separates editable and read-only fields", () => {
    const form = collectionOf("hosts").form;
    assert.deepEqual(
      readOnlyFields(form).map((item) => item.name),
      ["id", "date_created", "date_modified"],
    );
    assert.ok(!editableFields(form).some((item) => item.read_only));
    assert.equal(isComposite(field("x", "list")), true);
    assert.equal(isComposite(field("x", "keyed-map")), true);
    assert.equal(isComposite(field("x", "fieldset")), true);
    assert.equal(isComposite(field("x", "json")), false);
  });

  it("humanizes titles", () => {
    assert.equal(humanize("TinkerforgeSensorConfigModel"), "tinkerforge sensor config");
    assert.equal(humanize("FunctionCall"), "function call");
    assert.equal(humanize("reconnect_interval"), "reconnect interval");
  });

  it("creates initial values", () => {
    assert.deepEqual(initialValue(field("x", "text", { has_default: true, default: [1] })), [1]);
    assert.equal(initialValue(field("x", "text", { nullable: true })), null);
    assert.deepEqual(
      initialValue({
        ...field("x", "fieldset"),
        fields: [field("a", "integer"), field("id", "uuid", { read_only: true })],
      }),
      { a: "" },
    );
    assert.deepEqual(initialValue(field("x", "list")), []);
    assert.deepEqual(initialValue(field("x", "keyed-map")), {});
    assert.equal(initialValue(field("x", "checkbox")), false);
    assert.deepEqual(initialValue(field("x", "json", { type: "array" })), []);
    assert.deepEqual(initialValue(field("x", "json", { type: "object" })), {});
    assert.equal(initialValue(field("x", "json", { type: "any" })), null);
    assert.equal(initialValue(field("x", "select", { choices: ["a", "b"] })), "a");
    assert.equal(initialValue(field("x", "text")), "");
  });

  it("finds references and hints in the tree", () => {
    assert.deepEqual([...referencedSlugs(collectionOf("generic-sensors").form)], ["hosts"]);
    assert.deepEqual([...referencedSlugs(collectionOf("tinkerforge-sensors").form)], []);
    assert.equal(hasHint(collectionOf("hosts").form, "kraken-node-id"), true);
    assert.equal(hasHint(collectionOf("tinkerforge-sensors").form, "kraken-node-id"), false);
  });
});

describe("config nodes", () => {
  it("knows unassigned nodes", () => {
    for (const value of [null, undefined, "", ZERO_UUID]) {
      assert.equal(isUnassigned(value), true);
    }
    assert.equal(isUnassigned(NODE_ID), false);
  });

  it("shows node ids in a short form", () => {
    setKnownNodes([]);
    assert.deepEqual(nodeDisplay(NODE_ID), { text: "a4777632", title: NODE_ID, online: null, named: false });
    assert.equal(knownNode(NODE_ID), null);
  });

  it("shows known nodes by their name, with the host, the address and the state as the tooltip", () => {
    setKnownNodes([LAB1, null, {}]);
    assert.deepEqual(knownNodeIds(), [NODE_ID]);
    assert.equal(knownNode(NODE_ID.toUpperCase()), LAB1);
    assert.deepEqual(nodeDisplay(NODE_ID.toUpperCase()), {
      text: "Lab 1",
      title: `Lab 1\nlab1-pi (192.168.1.23)\nOnline\n${NODE_ID.toUpperCase()}`,
      online: true,
      named: true,
    });
    // A node that only published its online state
    setKnownNodes([{ node_id: NODE_ID, online: false, label: null, hostname: null, address: null, version: null }]);
    assert.deepEqual(nodeDisplay(NODE_ID), {
      text: "a4777632",
      title: `Offline\n${NODE_ID}`,
      online: false,
      named: false,
    });
    setKnownNodes([{ node_id: NODE_ID }]);
    assert.equal(nodeDisplay(NODE_ID).online, null);
    setKnownNodes(undefined);
    assert.deepEqual(knownNodeIds(), []);
  });

  it("formats the host and the state of a node", () => {
    assert.equal(hostText(LAB1), "lab1-pi (192.168.1.23)");
    assert.equal(hostText({ hostname: "lab1-pi", address: null }), "lab1-pi");
    assert.equal(hostText({ hostname: "", address: "192.168.1.23" }), "192.168.1.23");
    assert.equal(hostText({}), null);
    assert.equal(hostText(null), null);
    assert.equal(onlineText({ online: true }), "Online");
    assert.equal(onlineText({ online: false }), "Offline");
    assert.equal(onlineText({ online: null }), "State unknown");
    assert.equal(onlineText(null), "State unknown");
  });

  it("loads the known nodes", async () => {
    setKnownNodes([]);
    await loadKnownNodes(undefined);
    assert.deepEqual(knownNodeIds(), []);
    await loadKnownNodes("/dev", { fetchFn: fakeFetch({ "/dev": { nodes: [LAB1], devices: [] } }) });
    assert.deepEqual(knownNodeIds(), [NODE_ID]);
    // Errors keep the known nodes
    await loadKnownNodes("/dev", { fetchFn: async () => jsonResponse({ error: "down" }, 503) });
    assert.deepEqual(knownNodeIds(), [NODE_ID]);
    setKnownNodes([]);
  });

  it("lists the Kraken nodes of the graph", () => {
    assert.deepEqual(krakenNodeIds(data().graph), [NODE_ID]);
    assert.deepEqual(
      krakenNodeIds({ nodes: [{ kind: "kraken" }, { kind: "kraken", data: { node_id: "x", virtual: true } }] }),
      [],
    );
  });
});

describe("config hints", () => {
  it("formats numbers with digit groups", () => {
    assert.equal(formatNumber(4294967.295), "4 294 967.295");
    assert.equal(formatNumber(4223), "4223");
    assert.equal(formatNumber(-65535), "-65 535");
  });

  it("describes constraints", () => {
    assert.equal(constraintText({ minimum: 0, maximum: 4294967.295 }), "0 … 4 294 967.295");
    assert.equal(constraintText({ exclusiveMinimum: 0, exclusiveMaximum: 5 }), "> 0 … < 5");
    assert.equal(constraintText({ minimum: 0 }), "≥ 0");
    assert.equal(constraintText({ exclusiveMinimum: 0 }), "> 0");
    assert.equal(constraintText({ maximum: 9 }), "≤ 9");
    assert.equal(constraintText({ exclusiveMaximum: 9 }), "< 9");
    assert.equal(
      constraintText({ multipleOf: 2, minLength: 1, maxLength: 3, minItems: 1, maxItems: 2, pattern: "^a" }),
      "multiple of 2 · length 1 … 3 · items 1 … 2 · pattern ^a",
    );
    assert.equal(constraintText({ minLength: 1, maxItems: 4 }), "length ≥ 1 · items ≤ 4");
    assert.equal(constraintText(), "");
  });

  it("names types", () => {
    assert.equal(typeLabel(field("x", "json", { type: "array" })), "JSON list");
    assert.equal(typeLabel(field("x", "json", { type: "object" })), "JSON object");
    assert.equal(typeLabel(field("x", "json", { type: "any" })), "JSON");
    assert.equal(typeLabel(field("x", "uuid")), "UUID");
    assert.equal(typeLabel(field("x", "integer")), "integer");
  });

  it("builds the hint parts", () => {
    assert.deepEqual(hintParts(field("uid", "integer"), { unique: true }), ["integer", "required", "unique"]);
    assert.deepEqual(hintParts(field("port", "integer"), { unique: true, uniqueAmong: "enabled hosts" }), [
      "integer",
      "required",
      "unique among enabled hosts",
    ]);
    assert.deepEqual(hintParts(field("label", "integer"), { uniqueAmong: "enabled hosts" }), ["integer", "required"]);
    assert.deepEqual(hintParts(field("x", "number", { constraints: { minimum: 0 } }), { compact: true }), [
      "required",
      "≥ 0",
    ]);
    assert.deepEqual(hintParts(field("x", "number", { nullable: true }), { compact: true }), ["optional"]);
    assert.deepEqual(hintParts(field("x", "json", { type: "array", required: false }), { compact: true }), [
      "JSON list",
      "optional",
    ]);
    // "required" says that a text must not be empty, other lengths are shown
    const text = (constraints, options) =>
      hintParts(field("topic", "text", { constraints, ...options }), { compact: true });
    assert.deepEqual(text({ minLength: 1 }), ["required"]);
    assert.deepEqual(text({ minLength: 1 }, { required: false }), ["optional", "length ≥ 1"]);
    assert.deepEqual(text({ minLength: 2 }), ["required", "length ≥ 2"]);
    assert.deepEqual(text(undefined), ["required"]);
  });
});

describe("config presentation", () => {
  it("titles fields", () => {
    assert.equal(fieldTitle(field("uid", "integer")), "UID");
    assert.equal(fieldTitle({ name: "trigger", title: "Trigger Only On Change" }), "Trigger only on change");
    assert.equal(fieldTitle({ name: "reconnect_interval", title: "" }), "Reconnect interval");
    assert.equal(fieldTitle({ name: null, title: null }), "");
  });

  it("labels maps and lists", () => {
    const tf = collectionOf("tinkerforge-sensors").form.fields;
    // The channels are told apart by their sid and called channels, whatever their model is called
    const channels = listLabels(tf.find((item) => item.name === "channels"));
    assert.deepEqual([channels.key, channels.item], ["sid", "channel"]);
    const other = { ...field("extra", "keyed-map"), values: field(null, "integer", { title: "" }) };
    assert.deepEqual(mapLabels(other), {
      legend: "Extra",
      sub: "extra · map of key → entry",
      key: "key",
      item: "entry",
    });
    assert.equal(listLabels(tf.find((item) => item.name === "on_connect")).item, "function call");
    assert.equal(listLabels({ ...field("tags", "list"), items: field(null, "text", { title: "" }) }).item, "item");
  });

  it("names the model of a nested fieldset like the lists, unless the field has a description", () => {
    const generic = collectionOf("generic-sensors").form.fields;
    assert.equal(fieldsetSub(generic.find((item) => item.name === "on_read")), "on_read · function call");
    assert.equal(fieldsetSub({ ...field("x", "fieldset"), model: "FunctionCall", description: "Help" }), "Help");
    assert.equal(fieldsetSub(field("x", "fieldset")), null);
  });

  it("shows Tinkerforge UIDs in base58", () => {
    const uid = field("uid", "integer");
    assert.equal(isTinkerforgeUid("tinkerforge-sensors", uid), true);
    assert.equal(isTinkerforgeUid("labnode-sensors", uid), false);
    assert.equal(uidBase58(125633), "Dm6");
    assert.equal(uidBase58(-1), null);
    assert.equal(uidBase58("x"), null);
    assert.equal(liveHint("labnode-sensors", uid), null);
    const live = liveHint("tinkerforge-sensors", uid);
    assert.equal(live(" 125633 ")[1].textContent, "Dm6");
    assert.deepEqual(live("abc"), []);
  });

  it("derives collection URLs", () => {
    const root = { dataset: { collectionUrl: "/api/config/generic-sensors/", slug: "generic-sensors" } };
    assert.equal(collectionUrl(root, "hosts"), "/api/config/hosts/");
  });
});

describe("config list columns", () => {
  const ctx = { references: { hosts: documentsOf("hosts") } };
  const cells = (slug, doc) =>
    Object.fromEntries(listColumns(collectionOf(slug)).map((column) => [column.title, text(column.cell(doc, ctx))]));

  it("chooses the host columns", () => {
    const columns = listColumns(collectionOf("hosts"));
    assert.deepEqual(
      columns.map((column) => column.title),
      ["Driver", "Address", "Kraken node", "Reconnect interval", "Enumeration interval", "Enabled", "Modified"],
    );
    const [dmm, , , unassigned] = documentsOf("hosts");
    assert.deepEqual(cells("hosts", dmm), {
      Driver: "generic_ethernet2",
      Address: "192.168.1.50:5025",
      "Kraken node": "a4777632",
      "Reconnect interval": "5",
      "Enumeration interval": "–",
      Enabled: "Yes",
      Modified: "2026-11-28",
    });
    assert.equal(cells("hosts", unassigned)["Kraken node"], "Any node");
    assert.equal(cells("hosts", unassigned).Enabled, "No");
    const driver = columns[0].cell(unassigned, ctx);
    assert.equal(driver.className, "tag tag--disabled");
    assert.equal(columns[0].cell(dmm, ctx).className, "tag");
    assert.equal(columns[0].cell({ driver: "" }, ctx), "–");
    assert.equal(columns[1].cell({ sad: 0 }, ctx), "–"); // a host without an address
  });

  it("merges the address and shows the GPIB addresses", () => {
    assert.equal(addressText({ hostname: "h", port: 1, pad: 22, sad: 96 }), "h:1 · pad 22 · sad 96");
    assert.equal(addressText({ hostname: "h", port: 1, pad: null }), "h:1");
    assert.equal(addressText({ hostname: "2001:db8::1", port: 5025, pad: 3 }), "[2001:db8::1]:5025 · pad 3");
    assert.equal(addressText({ hostname: null, port: null, board: 0, pad: 5, sad: 0 }), "board 0 · pad 5");
    assert.equal(addressText({ sad: 0 }), "");
  });

  it("shows the node of a host", () => {
    const unassigned = nodeCell(null);
    assert.equal(unassigned.querySelector(".warning-icon").title, UNASSIGNED_WARNING);
    const node = nodeCell(NODE_ID);
    assert.equal(node.textContent, "a4777632");
    assert.equal(node.title, NODE_ID);
    assert.equal(node.className, "mono config-node-id");
    setKnownNodes([{ ...LAB1, online: false }]);
    const named = nodeCell(NODE_ID);
    assert.equal(named.textContent, "Lab 1");
    assert.match(named.title, /lab1-pi \(192\.168\.1\.23\)\nOffline/);
    assert.equal(named.className, "config-node-id config-node-id--offline");
    setKnownNodes([]);
  });

  it("shows references by label", () => {
    const [sensor] = documentsOf("generic-sensors");
    const row = cells("generic-sensors", sensor);
    assert.deepEqual(Object.keys(row), ["Driver", "Host", "Interval", "Channels", "Enabled", "Modified"]);
    assert.equal(row.Host, "DMM lab 101");
    const host = listColumns(collectionOf("generic-sensors")).find((column) => column.key === "host");
    assert.equal(text(host.cell({ host: "12345678-0000" }, { references: {} })), "12345678");
    assert.equal(
      text(host.cell({ host: HOST_ID }, { references: { hosts: [{ id: HOST_ID, label: "" }] } })),
      "6b1f2f0e",
    );
    assert.equal(host.cell({ host: null }, ctx), "–");
  });

  it("shows Tinkerforge UIDs in base58 and the number of channels", () => {
    const [sensor] = documentsOf("tinkerforge-sensors");
    assert.deepEqual(cells("tinkerforge-sensors", sensor), {
      UID: "125633 (Dm6)",
      Channels: "2",
      Enabled: "Yes",
      Modified: "2026-11-28",
    });
    const uid = listColumns(collectionOf("tinkerforge-sensors"))[0];
    assert.equal(uid.cell({ uid: "bad" }, ctx), "bad");
    assert.equal(uid.cell({}, ctx), "–");
    assert.equal(listColumns(collectionOf("tinkerforge-sensors"))[1].cell({}, ctx), "0");
    assert.equal(cells("labnode-sensors", documentsOf("labnode-sensors")[0]).UID, "1");
  });

  it("renders new scalar fields generically and skips composite ones", () => {
    const collection = fakeCollection([
      field("flag", "checkbox"),
      field("when", "datetime"),
      field("kind", "select", { choices: ["a", { b: 1 }] }),
      field("count", "integer"),
      field("tags", "list"),
      field("extra", "keyed-map"),
      field("args", "json"),
      field("nested", "fieldset"),
    ]);
    const columns = listColumns(collection);
    assert.deepEqual(
      columns.map((column) => column.key),
      ["flag", "when", "kind", "count", "date_modified"],
    );
    const row = { flag: true, when: "2026-01-02T03:04:00", kind: { b: 1 }, count: 3, date_modified: null };
    assert.deepEqual(
      columns.map((column) => text(column.cell(row, ctx))),
      ["Yes", "2026-01-02 03:04", '{"b":1}', "3", "–"],
    );
    assert.deepEqual(
      columns.map((column) => text(column.cell({}, ctx))),
      ["–", "–", "–", "–", "–"],
    );
    assert.equal(columns[3].className, "mono");
    // "Modified" shows only the date, but sorts by the full time
    assert.equal(columns[4].sortValue({ date_modified: "2026-01-02T03:04:00Z" }), "2026-01-02T03:04:00Z");
  });
});
