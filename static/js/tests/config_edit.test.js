import assert from "node:assert/strict";
import { CONFIG_CHANGES } from "../config/stream.js";
import { setKnownNodes } from "../config/nodes.js";
import { afterEach, describe, it } from "node:test";

import { deviceChoices, prefillOf, withDeviceId } from "../config/editor_data.js";
import { documentPanel, summaryBox } from "../config/editor_panels.js";
import { autoMount, mount } from "../pages/config_edit.js";
import {
  GENERIC_ID,
  HOST_ID,
  INVALID_ID,
  NODE_ID,
  TF_ID,
  collectionOf,
  data,
  documentsOf,
  schema,
} from "./config_fixtures.js";
import { ALTERNATIVE } from "../lib/confirm_dialog.js";
import { FakeLiveSocket, click, fakeFetch, fakeLocation, jsonResponse, tick, type } from "./helpers.js";

const SLUGS = ["hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"];
const SERVER_FIELDS = ["id", "date_created", "date_modified", "type"];
const strip = (doc) => Object.fromEntries(Object.entries(doc).filter(([key]) => !SERVER_FIELDS.includes(key)));

/** The server-rendered page: breadcrumbs and the mount element. */
function page(slug, docId = "", { canEdit = "true", graph = true } = {}) {
  document.body.replaceChildren();
  const parents = ["Configuration", "Tinkerforge sensors"].map((label) => {
    const item = document.createElement("a");
    item.className = "breadcrumbs__item";
    item.textContent = label;
    return item;
  });
  const crumb = document.createElement("span");
  crumb.className = "breadcrumbs__item breadcrumbs__item--current";
  crumb.textContent = docId ? "Edit" : "New";
  const root = document.createElement("div");
  root.id = "config-edit";
  Object.assign(root.dataset, {
    slug,
    docId,
    schemaUrl: "/api/config/schema/",
    collectionUrl: `/api/config/${slug}/`,
    listUrl: `/config/${slug}/`,
    configUrl: "/config/",
    storedDataUrl: "/api/config/stored-data/",
    canEdit,
  });
  if (graph) {
    root.dataset.graphUrl = "/api/topology/graph/";
  }
  document.body.append(...parents, crumb, root);
  return root;
}

function routes(overrides = {}) {
  const fixture = data();
  const documents = Object.fromEntries(
    SLUGS.flatMap((slug) => fixture.documents[slug].documents.map((doc) => [`/api/config/${slug}/${doc.id}/`, doc])),
  );
  return {
    "/api/config/schema/": schema(),
    "/api/topology/graph/": fixture.graph,
    ...Object.fromEntries(SLUGS.map((slug) => [`/api/config/${slug}/`, fixture.documents[slug]])),
    ...documents,
    ...overrides,
  };
}

const crumb = () => document.querySelector(".breadcrumbs__item--current").textContent;
const preview = (root) => JSON.parse(root.querySelector(".config-json__preview").textContent);

afterEach(() => document.body.replaceChildren());

describe("config editor: loading", () => {
  it("renders an existing Tinkerforge sensor", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    const doc = documentsOf("tinkerforge-sensors")[0];
    assert.equal(root.querySelector("h1").textContent, doc.label);
    assert.equal(crumb(), doc.label);
    assert.equal(document.title, `${doc.label} | Tinkerforge sensors | Configuration | Kraken`);
    assert.deepEqual(
      [...root.querySelectorAll(".config-actions .button")].map((node) => node.textContent),
      ["Delete", "Cancel", "Save"],
    );
    assert.equal(root.querySelector(".config-cancel").getAttribute("href"), "/config/tinkerforge-sensors/");
    const panel = [...root.querySelectorAll(".config-dl dt, .config-dl dd")].map((node) => node.textContent);
    assert.equal(panel[0], "UUID (read-only)");
    assert.equal(panel[1], TF_ID);
    assert.equal(root.querySelector(".config-dl dt .copy-button").title, "Copy UUID");
    assert.equal(root.querySelectorAll(".config-dl .copy-button").length, 1);
    assert.equal(panel[2], "Created");
    assert.match(panel[3], /^2026-03-11 \d\d:14$/);
    assert.equal(panel[4], "Modified");
    // The type of a sensor is given by its collection: it is shown, not edited
    assert.deepEqual(panel.slice(6), ["Type", "tinkerforge", "Collection", "Sensor"]);
    assert.equal(root.querySelector("[name=type]"), null);
    assert.deepEqual(preview(root), strip(doc));
    assert.equal(state.summary.hidden, true);
    assert.match(root.querySelector("[name=uid]").closest(".field").textContent, /base58 Dm6/);
  });

  it("updates the JSON preview while typing", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    type(root.querySelector("[name=label]"), "Renamed");
    assert.equal(preview(root).label, "Renamed");
  });

  it("offers the known Kraken nodes for hosts", async () => {
    const root = page("hosts", HOST_ID);
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    const nodeSelect = root.querySelector("[name=node_id]");
    assert.deepEqual(
      [...nodeSelect.options].map((option) => option.value),
      ["", NODE_ID, "__other__"],
    );
    assert.equal(nodeSelect.value, NODE_ID);
  });

  it("names the Kraken nodes and offers nodes that serve no host yet", async () => {
    const root = page("hosts", HOST_ID);
    root.dataset.devicesUrl = "/api/live/devices/";
    const other = "0b4f3f2e-1111-4222-8333-444455556666";
    const nodes = [
      {
        node_id: NODE_ID.toUpperCase(),
        online: true,
        label: "Lab 1",
        hostname: "lab1-pi",
        address: "192.168.1.23",
        version: "5.1.0",
      },
      { node_id: other, online: false, label: "Lab 2", hostname: "lab2-pi", address: null, version: "5.1.0" },
    ];
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/live/devices/": { nodes, devices: [] } })), document });
    const nodeSelect = root.querySelector("[name=node_id]");
    assert.deepEqual(
      [...nodeSelect.options].map((option) => option.value),
      ["", NODE_ID, other, "__other__"],
    );
    assert.equal(nodeSelect.options[1].textContent, `Lab 1 · ${NODE_ID}`);
    assert.match(nodeSelect.options[2].title, /lab2-pi\nOffline/);
    setKnownNodes([]);
  });

  it("updates the Kraken nodes live, keeping the chosen node", async () => {
    const root = page("hosts", HOST_ID);
    const socket = new FakeLiveSocket();
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document, socket });
    assert.ok(socket.streams.includes("devices"));
    const nodeSelect = root.querySelector("[name=node_id]");
    const other = "0b4f3f2e-1111-4222-8333-444455556666";
    socket.update("devices", {
      nodes: [
        { node_id: NODE_ID, online: true, label: "Lab 1" },
        { node_id: other, online: true, label: "Lab 2" },
      ],
      devices: [],
    });
    assert.deepEqual(
      [...nodeSelect.options].map((option) => option.textContent),
      ["Any node", `Lab 1 · ${NODE_ID}`, `Lab 2 · ${other}`, "Other…"],
    );
    assert.equal(nodeSelect.value, NODE_ID);
    socket.update("devices", { nodes: [{ node_id: NODE_ID, online: false, label: "Lab 1 (renamed)" }], devices: [] });
    assert.deepEqual(
      [...nodeSelect.options].map((option) => option.textContent),
      ["Any node", `Lab 1 (renamed) · ${NODE_ID}`, "Other…"],
    );
    assert.equal(nodeSelect.value, NODE_ID);
    assert.equal(state.form.read().value.node_id, NODE_ID);
    setKnownNodes([]);
  });

  it("works without the topology graph and referenced documents", async () => {
    let root = page("hosts", HOST_ID);
    await mount(root, {
      fetchFn: fakeFetch(routes({ "/api/topology/graph/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
    });
    assert.equal(root.querySelector("[name=node_id]").value, "__other__");
    root = page("hosts", HOST_ID, { graph: false });
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(root.querySelector("[name=node_id]").options.length, 2);
    root = page("generic-sensors", GENERIC_ID);
    await mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
    });
    assert.match(root.querySelector("[name=host]").textContent, /\(unknown\)/);
    root = page("generic-sensors", GENERIC_ID);
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(root.querySelector("[name=host]").selectedOptions[0].textContent, "DMM lab 101 · 192.168.1.50:5025");
  });

  it("shows the errors of an invalid stored document", async () => {
    const root = page("labnode-sensors", INVALID_ID);
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(state.summary.hidden, false);
    assert.equal(state.summary.querySelector("h2").textContent, "1 validation error");
    assert.match(state.summary.textContent, /does not match the current schema/);
    assert.equal(root.querySelector("[name=interval]").getAttribute("aria-invalid"), "true");
    assert.equal("_invalid" in preview(root), false);
  });

  it("replaces an invalid stored document with PUT", async () => {
    const root = page("labnode-sensors", INVALID_ID);
    const url = `/api/config/labnode-sensors/${INVALID_ID}/`;
    const stored = documentsOf("labnode-sensors").find((doc) => doc.id === INVALID_ID);
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) => jsonResponse(init.method ? { ...JSON.parse(init.body), id: INVALID_ID } : stored),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    // Unchanged: the form shows it repaired, which is a change of the stored document
    await state.requests.save();
    const put = fetchFn.calls.find((call) => call.init.method);
    assert.equal(put.init.method, "PUT");
    assert.deepEqual(JSON.parse(put.init.body), state.form.read().value);
    assert.equal(state.status.textContent, "Saved");
  });

  it("renders a new document with the defaults", async () => {
    const root = page("tinkerforge-sensors");
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(state.heading.textContent, "New Tinkerforge sensor");
    assert.equal(crumb(), "New");
    assert.equal(document.title, "New | Tinkerforge sensors | Configuration | Kraken");
    assert.equal(root.querySelector(".config-delete"), null);
    assert.deepEqual(preview(root), {
      enabled: true,
      label: null,
      description: "",
      channels: [],
      uid: "",
      on_connect: [],
    });
    assert.equal(root.querySelectorAll(".config-dl dd")[0].textContent, "Set when saved");
    // Nothing to copy before the document was saved
    assert.equal(root.querySelector(".config-dl .copy-button"), null);
  });

  it("is read-only for non-staff users", async () => {
    const root = page("tinkerforge-sensors", TF_ID, { canEdit: "false" });
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.deepEqual(
      [...root.querySelectorAll(".config-actions .button")].map((node) => node.textContent),
      ["Back to list"],
    );
    assert.equal(root.querySelector(".config-json__toggle"), null);
    assert.equal(root.querySelector(".config-form__lock").disabled, true);
  });

  it("shows load errors", async () => {
    const root = page("tinkerforge-sensors", "00000000-0000-0000-0000-000000000001");
    assert.equal(await mount(root, { fetchFn: fakeFetch(routes()), document }), null);
    assert.equal(root.querySelector(".alert--error").textContent, "Could not load the configuration: not found");
    assert.equal(await mount(page("nope"), { fetchFn: fakeFetch(routes()), document }), null);
    assert.equal(
      document.querySelector(".alert--error").textContent,
      "Could not load the configuration: Unknown collection nope",
    );
    const location = fakeLocation("/config/x/");
    await mount(page("hosts", HOST_ID), {
      fetchFn: async () => jsonResponse({ error: "Authentication required." }, 401),
      location,
      document,
    });
    assert.deepEqual(location.assigned, ["/accounts/login/?next=%2Fconfig%2Fx%2F"]);
  });

  it("retries while the database or the server is unavailable", async () => {
    const root = page("hosts", HOST_ID);
    let failure = () => jsonResponse({ error: "The configuration database is unavailable." }, 503);
    const timers = [];
    const setTimeoutFn = (callback, delay) => timers.push({ callback, delay });
    const flush = () => new Promise((resolve) => setImmediate(resolve));
    const mounted = mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/schema/": () => (failure ? failure() : jsonResponse(schema())) })),
      document,
      setTimeoutFn,
    });
    await flush();
    assert.equal(
      root.querySelector(".alert--error").textContent,
      "The configuration database is unavailable. The configuration is shown again as soon as the " +
        "database is reachable.",
    );
    assert.ok(root.querySelector(".alert--error .icon--cross"));
    assert.equal(timers.at(-1).delay, 5000);
    failure = () => {
      throw new TypeError("Failed to fetch");
    };
    timers.at(-1).callback();
    await flush();
    assert.equal(
      root.querySelector(".alert--error").textContent,
      "The connection to the server is lost. The configuration is shown again as soon as the server is reachable.",
    );
    failure = null;
    timers.at(-1).callback();
    assert.ok((await mounted).form);
    assert.doesNotMatch(root.textContent, /shown again/);
  });

  it("stops retrying when the page is gone or the session expired", async () => {
    const timers = [];
    const setTimeoutFn = (callback) => timers.push(callback);
    const flush = () => new Promise((resolve) => setImmediate(resolve));
    let root = page("hosts", HOST_ID);
    let mounted = mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/schema/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
      setTimeoutFn,
    });
    await flush();
    root.remove();
    timers.pop()();
    assert.equal(await mounted, null);

    root = page("hosts", HOST_ID);
    let status = 503;
    const location = fakeLocation("/config/x/");
    mounted = mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/schema/": () => jsonResponse({ error: "Down" }, status) })),
      document,
      setTimeoutFn,
      location,
    });
    await flush();
    status = 401;
    timers.pop()();
    assert.equal(await mounted, null);
    assert.deepEqual(location.assigned, []); // the header asks to log in again
    assert.equal(timers.length, 0);
  });

  it("names documents without label", async () => {
    const doc = { ...documentsOf("hosts")[0], label: null };
    const root = page("hosts", HOST_ID);
    await mount(root, { fetchFn: fakeFetch(routes({ [`/api/config/hosts/${HOST_ID}/`]: doc })), document });
    assert.equal(crumb(), "(no label)");
  });

  it("mounts automatically", async () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    assert.equal(autoMount(null), null);
    page("tinkerforge-sensors", TF_ID);
    const original = globalThis.fetch;
    globalThis.fetch = fakeFetch(routes());
    try {
      const state = await autoMount(document);
      assert.equal(state.doc.id, TF_ID);
    } finally {
      globalThis.fetch = original;
    }
  });
});

describe("config editor: saving", () => {
  it("saves the changed fields of an existing document with PATCH", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const saved = { ...documentsOf("tinkerforge-sensors")[0], label: "Renamed", date_modified: "2026-12-01T10:00:00Z" };
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          jsonResponse(init.method === "PATCH" ? saved : documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Renamed");
    assert.deepEqual(await state.requests.save(), saved);
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    assert.equal(patch.url, url);
    assert.deepEqual(JSON.parse(patch.init.body), { label: "Renamed" });
    assert.equal(state.heading.textContent, "Renamed");
    assert.equal(state.status.textContent, "Saved");
    assert.equal(state.saveButton.disabled, false);
  });

  it("warns if the database settings were not saved", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const available = { available: true, configured: true, reason: null };
    const unavailable = { available: false, configured: true, reason: "OperationalError: connection refused" };
    const loaded = { ...documentsOf("tinkerforge-sensors")[0], _data_db: available };
    let response = { ...loaded, _data_db: unavailable };
    const fetchFn = fakeFetch(
      routes({ [url]: (requestUrl, init) => jsonResponse(init.method === "PATCH" ? response : loaded) }),
    );
    const state = await mount(root, { fetchFn, document });
    assert.deepEqual(state.databases.dataDb, available);
    type(root.querySelector("[name=label]"), "Renamed");
    await state.requests.save();
    assert.deepEqual(state.databases.dataDb, unavailable);
    assert.equal(
      state.status.textContent,
      "Saved without the database settings: the sensor data database is unavailable",
    );
    const lost = { available: false, configured: true, reason: null, message: "Down." };
    response = { ...loaded, _data_db: available };
    type(root.querySelector("[name=label]"), "Again");
    await state.requests.save();
    response = { ...loaded, _data_db: lost };
    type(root.querySelector("[name=label]"), "Once more");
    await state.requests.save();
    assert.ok(state.status.classList.contains("config-status--warning"));
    assert.doesNotMatch(state.status.textContent, /sensor data/);
    // Unavailable before: no warning
    response = { ...loaded, _data_db: unavailable, label: "Again" };
    type(root.querySelector("[name=label]"), "Again");
    await state.requests.save();
    assert.equal(state.status.textContent, "Saved");
  });

  it("keeps the database settings when a newer version arrives without them", async () => {
    const root = page("generic-sensors", GENERIC_ID);
    const url = `/api/config/generic-sensors/${GENERIC_ID}/`;
    const [stored] = documentsOf("generic-sensors");
    const loaded = {
      ...stored,
      channels: [{ ...stored.channels[0], database: { enabled: true, label: "DMM" } }],
      _data_db: { available: true, configured: true, reason: null },
    };
    const state = await mount(root, { fetchFn: fakeFetch(routes({ [url]: loaded })), document });
    state.changes.onChange({
      op: "update",
      slug: "generic-sensors",
      id: GENERIC_ID,
      document: { ...documentsOf("generic-sensors")[0], label: "Newer", _revision: "r2" },
      user: "bob",
    });
    assert.deepEqual(state.doc.channels[0].database, { enabled: true, label: "DMM" });
    assert.equal(state.doc.label, "Newer");
  });

  it("creates a new document with POST and opens it", async () => {
    const root = page("hosts");
    const location = fakeLocation("/config/x/");
    const created = { ...documentsOf("hosts")[0], id: "11111111-2222-3333-4444-555555555555" };
    const fetchFn = fakeFetch(
      routes({
        "/api/config/hosts/": (requestUrl, init) =>
          jsonResponse(init.method === "POST" ? created : data().documents.hosts, init.method === "POST" ? 201 : 200),
      }),
    );
    const state = await mount(root, { fetchFn, location, document });
    type(root.querySelector("[name=hostname]"), "10.0.0.1");
    type(root.querySelector("[name=port]"), "4223");
    type(root.querySelector("[name=driver]"), "labnode");
    click(root.querySelector(".config-save"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const post = fetchFn.calls.find((call) => call.init.method === "POST");
    assert.deepEqual(JSON.parse(post.init.body), {
      hostname: "10.0.0.1",
      port: 4223,
      board: null,
      pad: null,
      sad: 0,
      driver: "labnode",
      node_id: "00000000-0000-0000-0000-000000000000",
      reconnect_interval: null,
      enumeration_interval: null,
      enabled: true,
      label: null,
      description: "",
    });
    // In place of the form: "back" leads to the list, not to the form that would create the host again
    assert.deepEqual(location.replaced, ["/config/hosts/11111111-2222-3333-4444-555555555555/"]);
    assert.deepEqual(location.assigned, []);
    assert.equal(state.saveButton.disabled, false);
  });

  it("prefills a new config of a device without one and creates it with the uuid of the device", async () => {
    const id = "7c2e1d4a-3b5f-4a6c-9d8e-0f1a2b3c4d66";
    const root = page("labnode-sensors");
    const location = { ...fakeLocation("/config/x/"), search: `?uid=1042&id=${id}` };
    const created = { ...documentsOf("labnode-sensors")[0], id };
    const fetchFn = fakeFetch(
      routes({
        "/api/config/labnode-sensors/": (requestUrl, init) =>
          jsonResponse(init.method === "POST" ? created : data().documents["labnode-sensors"], 201),
      }),
    );
    await mount(root, { fetchFn, location, document });
    assert.equal(root.querySelector("[name=uid]").value, "1042");
    // Not in the list of devices without a config (none loaded here): typed into "Other…"
    assert.equal(root.querySelector("[name=id]").value, "__other__");
    assert.equal(root.querySelector("[aria-label='UUID UUID']").value, id);
    // The id is a field of the form, not a read-only value of the document
    assert.equal(root.querySelector(".config-panel dt").textContent, "Created");
    click(root.querySelector(".config-save"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const post = JSON.parse(fetchFn.calls.find((call) => call.init.method === "POST").init.body);
    assert.equal(post.id, id);
    assert.equal(post.uid, 1042);
    assert.deepEqual(location.replaced, [`/config/labnode-sensors/${id}/`]);
  });

  it("lists the LabNodes without a config for a new LabNode config and takes the UID from the chosen one", async () => {
    const [found, other] = ["7c2e1d4a-3b5f-4a6c-9d8e-0f1a2b3c4d66", "1d2e3f4a-5b6c-4d7e-8f90-a1b2c3d4e5f6"];
    const gateway = { host_uuid: "11111111-2222-4333-8444-555555555555", driver: "labnode", label: "LabNode bus" };
    const devices = (uuids) => ({
      nodes: [],
      hosts: [gateway, { host_uuid: "99999999-2222-4333-8444-555555555555", driver: "tinkerforge2", label: "TF" }],
      devices: [
        ...uuids.map((uuid, index) => ({
          device_uuid: uuid,
          uid: 1042 + index,
          driver: "LabNode",
          host_uuid: gateway.host_uuid,
          configured: false,
        })),
        { device_uuid: "22222222-2222-4333-8444-555555555555", uid: 7, host_uuid: gateway.host_uuid, configured: true },
        { uid: 9, host_uuid: gateway.host_uuid, configured: false }, // no uuid (yet): cannot be chosen
        { uid: 125634, driver: "Temperature", host_uuid: "99999999-2222-4333-8444-555555555555", configured: false },
      ],
    });
    const root = page("labnode-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    const location = { ...fakeLocation("/config/x/"), search: `?uid=1042&id=${found}` };
    const socket = new FakeLiveSocket();
    const fetchFn = fakeFetch(routes({ "/api/live/devices/": devices([found]) }));
    await mount(root, { fetchFn, location, document, socket });
    const select = root.querySelector("[name=id]");
    const uid = root.querySelector("[name=uid]");
    const otherInput = root.querySelector("[aria-label='UUID UUID']");
    assert.deepEqual(
      [...select.options].map((option) => option.textContent),
      ["Select …", `LabNode · UID 1042 · LabNode bus · ${found}`, "Other…"],
    );
    // The link of the device selects it, its UID is given by the device
    assert.equal(select.value, found);
    assert.equal(otherInput.closest(".config-node-field").hidden, true);
    assert.equal(uid.value, "1042");
    assert.equal(uid.readOnly, true);
    assert.equal(uid.title, "Given by the selected device");
    assert.equal(uid.classList.contains("input--locked"), true);
    // A new LabNode is listed live, choosing it takes its UID
    socket.update("devices", devices([found, other]));
    assert.equal(select.options.length, 4);
    assert.equal(select.value, found);
    select.value = other;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    assert.equal(uid.value, "1043");
    // "Other…" unlocks the UID, keeping it
    select.value = "__other__";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    assert.equal(otherInput.closest(".config-node-field").hidden, false);
    assert.equal([uid.value, uid.readOnly, uid.hasAttribute("title")].join(), "1043,false,false");
    type(otherInput, other);
    // A typed UUID is picked from the list once it is listed, a chosen device that is gone moves to "Other…"
    socket.update("devices", devices([other]));
    assert.equal(select.value, other);
    assert.equal(uid.readOnly, true);
    socket.update("devices", devices([]));
    assert.equal(select.value, "__other__");
    assert.equal(otherInput.value, other);
    assert.equal(uid.readOnly, false);
    // "Select …" has no device either
    select.value = "";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    assert.equal(uid.readOnly, false);
    socket.update("devices", devices([]));
    assert.equal(select.value, "");
  });

  it("names the devices to choose from by type, UID and host", () => {
    const host = { host_uuid: "11111111-2222-4333-8444-555555555555", driver: "labnode" };
    const device = { device_uuid: "7c2e1d4a-3b5f-4a6c-9d8e-0f1a2b3c4d66", uid: 3, host_uuid: host.host_uuid };
    assert.deepEqual(
      deviceChoices(collectionOf("labnode-sensors"), { hosts: [host], devices: [{ ...device, configured: false }] }),
      [{ uuid: device.device_uuid, uid: 3, text: `Unknown device · UID 3 · ${host.host_uuid}` }],
    );
  });

  it("offers no devices if the list of devices cannot be loaded", async () => {
    const root = page("labnode-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    const fetchFn = fakeFetch(routes({ "/api/live/devices/": () => jsonResponse({ error: "Down" }, 503) }));
    await mount(root, { fetchFn, location: fakeLocation("/config/x/"), document });
    assert.deepEqual(
      [...root.querySelector("[name=id]").options].map((option) => option.value),
      ["", "__other__"],
    );
  });

  describe("channel names", () => {
    const LABNODE_ID = "5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55";
    const TEMPERATURE = {
      name: "Temperature Bricklet 2.0",
      channels: [{ sid: 0, name: "get_temperature" }],
      functions: [{ name: "reset", signature: "()" }],
    };
    const PID = { name: "PID Controller", channels: [{ sid: -1, name: "GET_INPUT" }] };
    /** The schema with the device types of the libraries (a small part of them). */
    const withTypes = () => {
      const fixture = schema();
      for (const collection of fixture.collections) {
        collection.device_types = {
          "tinkerforge-sensors": { 2113: TEMPERATURE },
          "labnode-sensors": { 0: PID },
        }[collection.slug];
      }
      return fixture;
    };
    const live = (devices) => ({ nodes: [], hosts: [], devices });
    const options = (root) =>
      [...root.querySelectorAll("[name='channels.channel']")].map((select) =>
        select.hidden ? null : select.selectedOptions[0].textContent,
      );
    const note = (root) => root.querySelector(".config-channel-note").textContent;
    /** The options of the function of the first call on connect, null while the names are entered. */
    const functions = (root) => {
      const choice = root.querySelector("[name='function.choice']");
      return choice.hidden ? null : [...choice.options].map((option) => option.value);
    };

    it("names the channels of a Tinkerforge device by its live type, following its UID", async () => {
      const root = page("tinkerforge-sensors", TF_ID);
      root.dataset.devicesUrl = "/api/live/devices/";
      const socket = new FakeLiveSocket();
      const temperature = { device_uuid: TF_ID, uid: 125633, device_type: 2113 };
      const fetchFn = fakeFetch(
        routes({ "/api/config/schema/": withTypes(), "/api/live/devices/": live([temperature]) }),
      );
      const state = await mount(root, { fetchFn, document, socket });
      assert.deepEqual(options(root), ["get_temperature (0)", "(1)"]);
      assert.equal(note(root), "The channels of the Temperature Bricklet 2.0.");
      // The functions of the device, the one of the document stays selectable
      assert.deepEqual(functions(root), ["reset", "set_moving_average_configuration", "__other__"]);
      // Another UID: its device is not online
      type(root.querySelector("[name=uid]"), "7");
      assert.deepEqual(options(root), [null, null]);
      assert.equal(note(root), "The channels are named while the device is online.");
      assert.equal(functions(root), null);
      type(root.querySelector("[name=uid]"), "125633");
      // The device goes offline and comes back, the keys are kept
      socket.update("devices", live([]));
      assert.deepEqual(options(root), [null, null]);
      socket.update("devices", { nodes: [] });
      socket.update("devices", live([temperature]));
      assert.deepEqual(options(root), ["get_temperature (0)", "(1)"]);
      assert.deepEqual(
        state.form.read().value.channels.map((channel) => channel.sid),
        [0, 1],
      );
      assert.deepEqual(
        state.form.read().value.on_connect.map((call) => call.function),
        ["set_moving_average_configuration"],
      );
    });

    it("names the channels of a LabNode by the live device of its id", async () => {
      const root = page("labnode-sensors", LABNODE_ID);
      root.dataset.devicesUrl = "/api/live/devices/";
      const pid = { device_uuid: LABNODE_ID, uid: 99, device_type: 0 };
      const fetchFn = fakeFetch(routes({ "/api/config/schema/": withTypes(), "/api/live/devices/": live([pid]) }));
      await mount(root, { fetchFn, document, socket: null });
      assert.deepEqual(options(root), ["(0)", "(17)"]);
      assert.deepEqual(
        [...root.querySelector("[name='channels.channel']").options].map((option) => option.textContent),
        ["GET_INPUT (-1)", "(0)", "Other…"],
      );
    });

    it("shows the sids while the devices cannot be loaded", async () => {
      const root = page("tinkerforge-sensors", TF_ID);
      root.dataset.devicesUrl = "/api/live/devices/";
      const fetchFn = fakeFetch(
        routes({
          "/api/config/schema/": withTypes(),
          "/api/live/devices/": () => jsonResponse({ error: "Down" }, 503),
        }),
      );
      await mount(root, { fetchFn, document, socket: null });
      assert.deepEqual(options(root), [null, null]);
      assert.equal(note(root), "The channels are named while the device is online.");
    });
  });

  it("reads the prefill of a new document from the query", () => {
    const tinkerforge = collectionOf("tinkerforge-sensors");
    const labnode = collectionOf("labnode-sensors");
    assert.deepEqual(prefillOf(tinkerforge, "?uid=125634&id=x"), { uid: 125634 }); // the id is created by the server
    assert.deepEqual(prefillOf(labnode, "?uid=12a&id=x"), { id: "x" });
    assert.deepEqual(prefillOf(labnode, ""), {});
    const editable = withDeviceId(labnode).form.fields.find((field) => field.name === "id");
    assert.equal(editable.read_only, false);
    assert.equal(editable.required, true);
    assert.equal(labnode.form.fields.find((field) => field.name === "id").read_only, true); // not changed
    assert.equal(documentPanel(labnode, null).querySelector("dd").textContent, "Set when saved");
  });

  it("asks for the uuid of a new LabNode config, but not of other new configs or stored LabNode configs", async () => {
    const root = page("labnode-sensors");
    const fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, location: fakeLocation("/config/x/"), document });
    const select = root.querySelector("[name=id]");
    assert.equal(select.value, "");
    type(root.querySelector("[name=uid]"), "7");
    click(root.querySelector(".config-save"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(
      fetchFn.calls.some((call) => call.init.method === "POST"),
      false,
    );
    assert.match(root.querySelector(".config-summary").textContent, /id: This field is required/);
    select.value = "__other__";
    select.dispatchEvent(new Event("change", { bubbles: true }));
    type(root.querySelector("[aria-label='UUID UUID']"), "not-a-uuid");
    click(root.querySelector(".config-save"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.match(root.querySelector(".config-summary").textContent, /id: Not a valid UUID/);

    await mount(page("tinkerforge-sensors"), {
      fetchFn: fakeFetch(routes()),
      location: fakeLocation("/config/x/"),
      document,
    });
    assert.equal(document.querySelector("[name=id]"), null);
    const stored = documentsOf("labnode-sensors")[0];
    await mount(page("labnode-sensors", stored.id), {
      fetchFn: fakeFetch(routes()),
      location: fakeLocation("/config/x/"),
      document,
    });
    assert.equal(document.querySelector("[name=id]"), null);
    assert.equal(document.querySelector(".config-panel dd").textContent, stored.id);
  });

  it("checks cheap things on the client", async () => {
    const root = page("tinkerforge-sensors");
    const fetchFn = fakeFetch(routes());
    const state = await mount(root, { fetchFn, document });
    assert.equal(await state.requests.save(), null);
    assert.equal(
      fetchFn.calls.some((call) => call.init.method === "POST"),
      false,
    );
    assert.equal(state.summary.querySelector("h2").textContent, "1 validation error");
    assert.equal(document.activeElement, root.querySelector("[name=uid]"));
    assert.equal(root.querySelector("[name=uid]").getAttribute("aria-invalid"), "true");
  });

  it("maps 422 errors to the fields", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const { errors } = data();
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH"
            ? jsonResponse(errors["tinkerforge-sensors"], 422)
            : jsonResponse(documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    assert.equal(await state.requests.save(), null);
    assert.equal(state.summary.querySelector("h2").textContent, "2 validation errors");
    const links = [...state.summary.querySelectorAll("li")].map((li) => li.textContent);
    assert.deepEqual(links, [
      "channels.1.interval: Input should be greater than or equal to 0",
      "on_connect.0.timeout: Input should be greater than or equal to 0",
    ]);
    const invalid = [...root.querySelectorAll("[aria-invalid=true]")];
    assert.equal(invalid.length, 2);
    assert.equal(invalid[0].closest(".config-item").classList.contains("fieldset--invalid"), true);
    assert.equal(invalid[0].closest(".field").querySelector(".field__error").textContent, "Must be ≥ 0");
    click(state.summary.querySelector("li button"));
    assert.equal(document.activeElement, invalid[0]);
    // A second save clears the old marks first
    await state.requests.save();
    assert.equal(root.querySelectorAll("[aria-invalid=true]").length, 2);
  });

  it("shows which unique fields clash", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH"
            ? jsonResponse(data().duplicate, 409)
            : jsonResponse(documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.equal(state.summary.querySelector("h2").textContent, "Duplicate");
    assert.match(state.summary.textContent, /uid 125633\.uid: already used by another of the Tinkerforge sensors/);
    assert.equal(
      root.querySelector("[name=uid]").closest(".field").querySelector(".field__error").textContent,
      "Must be unique among Tinkerforge sensors: another one has the same uid",
    );
  });

  it("marks the topic of the channel that another enabled sensor publishes on", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH"
            ? jsonResponse(data().duplicate_topic, 409)
            : jsonResponse(documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.match(state.summary.textContent, /channels\.1\.topic: already used by another of the enabled sensors/);
    const topics = [...root.querySelectorAll("[name=topic]")];
    assert.deepEqual(
      topics.map((input) => input.getAttribute("aria-invalid")),
      [null, "true"],
    );
    assert.equal(
      topics[1].closest(".field").querySelector(".field__error").textContent,
      "Must be unique among enabled sensors: another one has the same topic",
    );
    // The entry of the summary leads to the topic
    click(state.summary.querySelector("li button"));
    assert.equal(document.activeElement, topics[1]);
  });

  it("names a duplicate without a known place or group of documents", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const duplicate = { error: "A document with the same uid already exists.", details: { fields: ["uid"] } };
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH" ? jsonResponse(duplicate, 409) : jsonResponse(documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.match(state.summary.textContent, /uid: already used by another document/);
    assert.equal(
      root.querySelector("[name=uid]").closest(".field").querySelector(".field__error").textContent,
      "Must be unique: another document has the same uid",
    );
  });

  it("says among which documents the unique fields clash", async () => {
    const root = page("hosts", HOST_ID);
    const url = `/api/config/hosts/${HOST_ID}/`;
    const response = {
      error: "Another of the enabled hosts has the same hostname, port.",
      details: { fields: ["hostname", "port"], among: "enabled hosts" },
    };
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH" ? jsonResponse(response, 409) : jsonResponse(documentsOf("hosts")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.equal(state.summary.querySelector("h2").textContent, "Duplicate");
    assert.match(state.summary.textContent, /hostname: already used by another of the enabled hosts/);
    for (const name of ["hostname", "port"]) {
      assert.equal(
        root.querySelector(`[name=${name}]`).closest(".field").querySelector(".field__error").textContent,
        "Must be unique among enabled hosts: another one has the same hostname and port",
      );
    }
  });

  it("handles 409 errors without fields and unknown fields", async () => {
    const root = page("hosts", HOST_ID);
    const url = `/api/config/hosts/${HOST_ID}/`;
    let response = { error: "Duplicate.", details: null };
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH" ? jsonResponse(response, 409) : jsonResponse(documentsOf("hosts")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.equal(state.summary.querySelectorAll("li").length, 0);
    response = { error: "Duplicate.", details: { fields: ["hostname", "gone"] } };
    await state.requests.save();
    assert.equal(state.summary.querySelectorAll("li").length, 2);
    assert.equal(state.summary.querySelectorAll("li button").length, 1);
  });

  it("shows other save errors and redirects on 401", async () => {
    const root = page("hosts", HOST_ID);
    const url = `/api/config/hosts/${HOST_ID}/`;
    let status = 503;
    let details;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "PATCH"
            ? jsonResponse({ error: `Error ${status}`, details }, status)
            : jsonResponse(documentsOf("hosts")[0]),
      }),
    );
    const location = fakeLocation("/config/x/");
    const state = await mount(root, { fetchFn, location, document });
    type(root.querySelector("[name=label]"), "Edited");
    await state.requests.save();
    assert.equal(state.alert.hidden, false);
    assert.equal(state.alert.textContent, "Error 503");
    // The reason given by the database, e.g. for 503
    details = "No replica set members match selector";
    await state.requests.save();
    assert.equal(state.alert.textContent, "Error 503 (No replica set members match selector)");
    details = "";
    await state.requests.save();
    assert.equal(state.alert.textContent, "Error 503");
    status = 401;
    await state.requests.save();
    assert.equal(state.alert.hidden, true);
    assert.equal(location.assigned.length, 1);
  });
});

describe("config editor: deleting", () => {
  const url = `/api/config/hosts/${HOST_ID}/`;

  it("asks before deleting and goes back to the list", async () => {
    const root = page("hosts", HOST_ID);
    const location = fakeLocation("/config/x/");
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          jsonResponse(
            init.method === "DELETE" ? undefined : documentsOf("hosts")[0],
            init.method === "DELETE" ? 204 : 200,
          ),
      }),
    );
    const questions = [];
    let answer = null;
    const state = await mount(root, {
      fetchFn,
      location,
      document,
      confirmDelete: async (content) => questions.push(content) && answer,
    });
    assert.equal(await state.requests.remove(), false);
    // The host's sensors stop: named from the topology graph, to delete as well
    assert.deepEqual(questions, [
      {
        title: 'Delete "DMM lab 101"?',
        text: "This cannot be undone.",
        groups: [
          {
            text: "1 generic sensor uses this host and stops until it gets another one. Delete as well:",
            options: [{ value: `generic-sensors/${GENERIC_ID}`, label: "DMM lab 101 voltage" }],
          },
        ],
        checkedNote:
          "Deleting the sensor config will not delete the sensor data. To prevent orphaned data, keep the sensors.",
      },
    ]);
    assert.equal(
      fetchFn.calls.some((call) => call.init.method === "DELETE"),
      false,
    );
    answer = [];
    click(root.querySelector(".config-delete"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(
      fetchFn.calls.filter((call) => call.init.method === "DELETE").map((call) => call.url),
      [url],
    );
    // In place of the page of the deleted host: "back" does not lead to a document that is gone
    assert.deepEqual(location.replaced, ["/config/hosts/"]);
    assert.deepEqual(location.assigned, []);
  });

  it("does not warn about the sensors of a host that have no stored data", async () => {
    const stored = "/api/config/stored-data/";
    const fetchFn = fakeFetch(
      routes({ [url]: documentsOf("hosts")[0], [stored]: { stored: { [GENERIC_ID]: false } } }),
    );
    const questions = [];
    const confirmDelete = async (content) => questions.push(content) && null;
    const state = await mount(page("hosts", HOST_ID), { fetchFn, document, confirmDelete });
    await state.requests.remove();
    assert.deepEqual(JSON.parse(fetchFn.calls.at(-1).init.body), { ids: [GENERIC_ID] });
    assert.deepEqual(questions[0].groups[0].options, [
      { value: `generic-sensors/${GENERIC_ID}`, label: "DMM lab 101 voltage", quiet: true },
    ]);
    assert.equal("checkedNote" in questions[0], false);
  });

  it("deletes the checked sensors first, and keeps the host if one cannot be deleted", async () => {
    const sensorUrl = `/api/config/generic-sensors/${GENERIC_ID}/`;
    let sensorStatus = 500;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          jsonResponse(
            init.method === "DELETE" ? undefined : documentsOf("hosts")[0],
            init.method === "DELETE" ? 204 : 200,
          ),
        [sensorUrl]: () => jsonResponse(sensorStatus === 204 ? undefined : { error: "Broken" }, sensorStatus),
      }),
    );
    const deletes = () => fetchFn.calls.filter((call) => call.init.method === "DELETE").map((call) => call.url);
    const location = fakeLocation("/config/x/");
    const confirmDelete = async (content) => content.groups[0].options.map((option) => option.value);
    const state = await mount(page("hosts", HOST_ID), { fetchFn, location, document, confirmDelete });
    assert.equal(await state.requests.remove(), false);
    assert.deepEqual(deletes(), [sensorUrl]);
    assert.equal(state.alert.textContent, "The host was not deleted: Broken");
    // Deleted meanwhile: the host is deleted all the same
    sensorStatus = 404;
    assert.equal(await state.requests.remove(), true);
    assert.deepEqual(deletes(), [sensorUrl, sensorUrl, url]);
    sensorStatus = 401;
    const login = fakeLocation("/config/x/");
    const other = await mount(page("hosts", HOST_ID), { fetchFn, location: login, document, confirmDelete });
    assert.equal(await other.requests.remove(), false);
    assert.match(login.assigned[0], /^\/accounts\/login\//);
    sensorStatus = 204;
    const done = fakeLocation("/config/x/");
    const last = await mount(page("hosts", HOST_ID), { fetchFn, location: done, document, confirmDelete });
    assert.equal(await last.requests.remove(), true);
    assert.deepEqual(done.replaced, ["/config/hosts/"]);
  });

  it("asks without the sensors if the graph cannot be loaded", async () => {
    const questions = [];
    const confirmDelete = async (content) => questions.push(content.groups.length) && null;
    const down = () => jsonResponse({ error: "Down" }, 503);
    const fetchFn = fakeFetch(routes({ [url]: documentsOf("hosts")[0], "/api/topology/graph/": down }));
    let state = await mount(page("hosts", HOST_ID), { fetchFn, document, confirmDelete });
    await state.requests.remove();
    state = await mount(page("hosts", HOST_ID, { graph: false }), {
      fetchFn: fakeFetch(routes({ [url]: documentsOf("hosts")[0] })),
      document,
      confirmDelete,
    });
    await state.requests.remove();
    assert.deepEqual(questions, [0, 0]);
  });

  it("asks with the devices the hosts find now, if they can be loaded", async () => {
    const groups = [];
    const confirmDelete = async (content) => groups.push(content.groups.length) && null;
    for (const devices of [{ nodes: [], devices: [] }, {}, () => jsonResponse({ error: "Down" }, 503)]) {
      const root = page("hosts", HOST_ID);
      root.dataset.devicesUrl = "/api/live/devices/";
      const fetchFn = fakeFetch(routes({ [url]: documentsOf("hosts")[0], "/api/live/devices/": devices }));
      const state = await mount(root, { fetchFn, document, confirmDelete });
      await state.requests.remove();
      assert.ok(fetchFn.calls.some((call) => call.url === "/api/live/devices/"));
    }
    // The generic sensor of the host is named in each case
    assert.deepEqual(groups, [1, 1, 1]);
  });

  it("asks with its own dialog by default", async () => {
    const fetchFn = fakeFetch(routes({ [url]: documentsOf("hosts")[0] }));
    const state = await mount(page("hosts", HOST_ID), { fetchFn, document });
    const removed = state.requests.remove();
    await new Promise((resolve) => setTimeout(resolve, 0));
    const dialog = document.querySelector("dialog.confirm-dialog");
    assert.equal(dialog.querySelector("h2").textContent, 'Delete "DMM lab 101"?');
    dialog.querySelector(".confirm-dialog__actions .button:not(.button--danger)").click();
    assert.equal(await removed, false);
    assert.equal(document.querySelector("dialog.confirm-dialog"), null);
  });

  it("shows delete errors and redirects on 401", async () => {
    const root = page("hosts", HOST_ID);
    const location = fakeLocation("/config/x/");
    let status = 404;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          init.method === "DELETE"
            ? jsonResponse({ error: `Error ${status}` }, status)
            : jsonResponse(documentsOf("hosts")[0]),
      }),
    );
    const state = await mount(root, { fetchFn, location, document, confirmDelete: async () => [] });
    assert.equal(await state.requests.remove(), false);
    assert.equal(state.alert.textContent, "Error 404");
    status = 401;
    assert.equal(await state.requests.remove(), false);
    assert.equal(location.assigned.length, 1);
    assert.match(location.assigned[0], /^\/accounts\/login\//);
  });
});

describe("config editor: raw JSON", () => {
  it("edits the raw JSON and renders the form from it", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    click(state.json.rawToggle);
    assert.equal(state.json.rawToggle.getAttribute("aria-pressed"), "true");
    assert.equal(state.json.rawToggle.textContent, "Back to form");
    assert.equal(state.json.rawInput.hidden, false);
    assert.equal(state.json.preview.hidden, true);
    assert.equal(root.querySelector(".config-form__lock").disabled, true);
    const value = JSON.parse(state.json.rawInput.value);
    value.label = "From JSON";
    value.channels.push({ sid: 7, interval: 2, topic: "t", unit: "u" });
    state.json.rawInput.value = JSON.stringify(value);
    click(state.json.rawToggle);
    assert.equal(state.json.raw, false);
    assert.equal(root.querySelector("[name=label]").value, "From JSON");
    assert.deepEqual(
      [...root.querySelectorAll("[name='channels.key']")].map((input) => input.value),
      ["0", "1", "7"],
    );
    assert.equal(root.querySelector(".config-form__lock").disabled, false);
    assert.equal(preview(root).channels[2].trigger_only_on_change, true);
  });

  it("keeps raw mode if the JSON is invalid", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    state.setRaw(true);
    state.json.rawInput.value = "{";
    assert.equal(state.setRaw(false), false);
    assert.equal(state.json.raw, true);
    assert.match(state.json.rawError.textContent, /^Invalid JSON: /);
    assert.equal(state.json.rawError.hidden, false);
    state.json.rawInput.value = "[1]";
    assert.equal(state.setRaw(false), false);
    assert.equal(state.json.rawError.textContent, "Invalid JSON: The document must be a JSON object");
    state.json.rawInput.value = '{"uid": 9007199254740993}';
    assert.equal(state.setRaw(false), false);
    assert.match(state.json.rawError.textContent, /9007199254740993 is too large/);
    state.json.rawInput.value = "null";
    assert.equal(await state.requests.save(), null);
    assert.equal(state.json.raw, true);
  });

  it("saves from raw mode", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          jsonResponse(
            init.method === "PATCH"
              ? { ...documentsOf("tinkerforge-sensors")[0], ...JSON.parse(init.body) }
              : documentsOf("tinkerforge-sensors")[0],
          ),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    state.setRaw(true);
    state.json.rawInput.value = JSON.stringify({ ...JSON.parse(state.json.rawInput.value), uid: 42 });
    const saved = await state.requests.save();
    assert.equal(saved.uid, 42);
    assert.equal(state.json.raw, false);
    assert.equal(state.json.rawError.hidden, true);
  });
});

describe("config editor: unsaved changes", () => {
  /** Whether leaving the page now asks first. */
  const asks = (state) => {
    const event = new Event("beforeunload", { cancelable: true });
    state.unloadHandler(event);
    return event.defaultPrevented;
  };

  it("asks before leaving with edits, also in the raw JSON, but not without", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const listeners = [];
    const win = { addEventListener: (name) => listeners.push(name) };
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document, window: win });
    assert.ok(listeners.includes("beforeunload"));
    assert.equal(state.hasChanges(), false);
    assert.equal(asks(state), false);
    type(root.querySelector("[name=label]"), "Renamed");
    assert.equal(asks(state), true);
    type(root.querySelector("[name=label]"), documentsOf("tinkerforge-sensors")[0].label);
    assert.equal(state.hasChanges(), false);
    state.setRaw(true);
    assert.equal(state.hasChanges(), false);
    state.json.rawInput.value = "{";
    assert.equal(state.hasChanges(), true);
    state.json.rawInput.value = "{}";
    state.discard();
    assert.equal(state.hasChanges(), false);
  });

  it("counts a removed entry as a change", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn: fakeFetch(routes()), document });
    state.setRaw(true);
    const value = JSON.parse(state.json.rawInput.value);
    value.channels.pop();
    state.json.rawInput.value = JSON.stringify(value);
    state.setRaw(false);
    assert.equal(state.hasChanges(), true);
  });

  it("does not ask after saving, or for read-only users", async () => {
    const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;
    const saved = { ...documentsOf("tinkerforge-sensors")[0], label: "Renamed", date_modified: "2026-12-01T10:00:00Z" };
    const fetchFn = fakeFetch(
      routes({
        [url]: (requestUrl, init) =>
          jsonResponse(init.method === "PATCH" ? saved : documentsOf("tinkerforge-sensors")[0]),
      }),
    );
    let root = page("tinkerforge-sensors", TF_ID);
    let state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Renamed");
    await state.requests.save();
    assert.equal(state.hasChanges(), false);
    root = page("tinkerforge-sensors", TF_ID, { canEdit: "false" });
    state = await mount(root, { fetchFn, document });
    type(root.querySelector("[name=label]"), "Renamed");
    assert.equal(state.hasChanges(), false);
  });

  it("does not ask when the own save or deletion leaves the page", async () => {
    const created = { ...documentsOf("hosts")[0], id: "11111111-2222-3333-4444-555555555555" };
    const fetchFn = fakeFetch(
      routes({
        "/api/config/hosts/": (requestUrl, init) =>
          jsonResponse(init.method === "POST" ? created : data().documents.hosts, init.method === "POST" ? 201 : 200),
        [`/api/config/hosts/${HOST_ID}/`]: (requestUrl, init) =>
          jsonResponse(
            init.method === "DELETE" ? undefined : documentsOf("hosts")[0],
            init.method === "DELETE" ? 204 : 200,
          ),
      }),
    );
    let root = page("hosts");
    let state = await mount(root, { fetchFn, location: fakeLocation("/config/x/"), document });
    type(root.querySelector("[name=hostname]"), "10.0.0.1");
    type(root.querySelector("[name=port]"), "4223");
    type(root.querySelector("[name=driver]"), "labnode");
    assert.equal(state.hasChanges(), true);
    await state.requests.save();
    assert.equal(state.hasChanges(), false);
    root = page("hosts", HOST_ID);
    state = await mount(root, {
      fetchFn,
      location: fakeLocation("/config/x/"),
      document,
      confirmDelete: async () => [],
    });
    type(root.querySelector("[name=hostname]"), "10.0.0.2");
    assert.equal(state.hasChanges(), true);
    assert.equal(await state.requests.remove(), true);
    assert.equal(state.hasChanges(), false);
  });
});

describe("config editor: helpers", () => {
  it("names a new document by the item name of its collection, keeping brand names", async () => {
    for (const [slug, title] of [
      ["hosts", "New sensor host"],
      ["labnode-sensors", "New LabNode sensor"],
    ]) {
      const state = await mount(page(slug), {
        fetchFn: fakeFetch(routes()),
        location: fakeLocation("/config/x/"),
        document,
      });
      assert.equal(state.heading.textContent, title);
    }
  });

  it("shows missing read-only values", () => {
    const panel = documentPanel(collectionOf("hosts"), { id: HOST_ID });
    assert.deepEqual(
      [...panel.querySelectorAll("dd")].map((node) => node.textContent),
      [HOST_ID, "–", "–", "SensorHost"],
    );
    const extra = collectionOf("hosts");
    extra.form.fields.push({ name: "revision", title: "Revision", read_only: true, widget: "integer" });
    assert.equal(documentPanel(extra, { revision: 3 }).querySelectorAll("dd")[3].textContent, "3");
    assert.equal(documentPanel(extra, {}).querySelectorAll("dd")[3].textContent, "–");
  });

  it("lists summary entries without fields", () => {
    const box = document.createElement("section");
    summaryBox(box, "1 validation error", [{ path: "document", message: "Root", control: null }]);
    assert.equal(box.querySelector("li").textContent, "document: Root");
    assert.equal(box.querySelector("li button"), null);
  });
});

describe("config editor: copy JSON", () => {
  /** Timers that run when `flush()` is called. */
  function fakeTimers() {
    const timers = new Map();
    let next = 1;
    return {
      setTimeoutFn: (fn) => {
        timers.set(next, fn);
        return next++;
      },
      clearTimeoutFn: (id) => timers.delete(id),
      flush: () => {
        for (const [id, fn] of [...timers]) {
          timers.delete(id);
          fn();
        }
      },
      timers,
    };
  }

  async function editor({ canEdit = "true", clipboard } = {}) {
    const timers = fakeTimers();
    const state = await mount(page("hosts", HOST_ID, { canEdit }), {
      fetchFn: fakeFetch(routes()),
      location: fakeLocation("/config/x/"),
      clipboard,
      ...timers,
    });
    return { state, timers };
  }

  it("copies the JSON preview with the Clipboard API and resets the label", async () => {
    const written = [];
    const { state, timers } = await editor({ clipboard: { writeText: async (text) => written.push(text) } });
    assert.equal(state.json.copyButton.textContent, "Copy");
    assert.equal(state.json.copyButton.nextElementSibling, state.json.rawToggle);
    assert.equal(await state.json.copy(), true);
    assert.deepEqual(written, [state.json.preview.textContent]);
    assert.deepEqual(JSON.parse(written[0]).port, documentsOf("hosts").find((doc) => doc.id === HOST_ID).port);
    assert.equal(state.json.copyButton.textContent, "Copied");
    await state.json.copy(); // A second copy restarts the timer
    assert.equal(timers.timers.size, 1);
    timers.flush();
    assert.equal(state.json.copyButton.textContent, "Copy");
  });

  it("copies the raw JSON while it is edited", async () => {
    const written = [];
    const { state } = await editor({ clipboard: { writeText: async (text) => written.push(text) } });
    state.setRaw(true);
    state.json.rawInput.value = '{"label": "edited"}';
    click(state.json.copyButton);
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(written, ['{"label": "edited"}']);
  });

  it("falls back to execCommand without the Clipboard API, also for read-only users", async () => {
    const { state } = await editor({ canEdit: "false", clipboard: undefined });
    assert.equal(document.querySelector(".config-json__toggle"), null); // No "Edit raw", but "Copy"
    assert.equal(document.querySelector(".config-json__copy"), state.json.copyButton);
    const copied = [];
    document.execCommand = (command) => {
      const area = document.querySelector("textarea.visually-hidden");
      copied.push([command, area.value, area.selectionEnd === area.value.length]);
      return true;
    };
    state.json.copyButton.focus();
    try {
      assert.equal(await state.json.copy(), true);
    } finally {
      delete document.execCommand;
    }
    assert.deepEqual(copied, [["copy", state.json.preview.textContent, true]]);
    assert.equal(document.querySelector("textarea.visually-hidden"), null);
    assert.equal(document.activeElement, state.json.copyButton);
  });

  it("reports when copying failed", async () => {
    const denied = { writeText: async () => Promise.reject(new Error("denied")) };
    const { state } = await editor({ clipboard: denied });
    // jsdom has no execCommand: the fallback fails too
    assert.equal(await state.json.copy(), false);
    assert.equal(state.json.copyButton.textContent, "Copy failed");
    document.execCommand = () => {
      throw new Error("not allowed");
    };
    try {
      assert.equal(await state.json.copy(), false);
    } finally {
      delete document.execCommand;
    }
  });
});

describe("config editor: sensor data database", () => {
  // The database section of a channel (configdb.schema.database_field()), added to the Tinkerforge channels
  const DATABASE = {
    name: "database",
    title: "Database",
    description: "Whether the data of this channel is stored in the sensor data database.",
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
        description: null,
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
        description: null,
        required: false,
        nullable: false,
        read_only: false,
        has_default: true,
        default: "",
        constraints: {},
        type: "string",
        widget: "text",
      },
    ],
  };
  const AVAILABLE = { available: true, configured: true, reason: null };
  const ONLINE = { state: "connected", connected: true, configured: true, reason: null };
  const OFFLINE = { state: "disconnected", connected: false, configured: true, reason: "connection refused" };
  const url = `/api/config/tinkerforge-sensors/${TF_ID}/`;

  function sensorRoutes(doc, extra = {}) {
    const withDb = schema();
    const channels = withDb.collections
      .find((item) => item.slug === "tinkerforge-sensors")
      .form.fields.find((item) => item.name === "channels");
    channels.items.fields = [...channels.items.fields.filter((item) => item.name !== "database"), DATABASE];
    return routes({ "/api/config/schema/": withDb, [url]: doc, ...extra });
  }
  const sensor = (dataDb = AVAILABLE) => {
    const doc = documentsOf("tinkerforge-sensors")[0];
    for (const channel of doc.channels) {
      channel.database = dataDb.available ? { enabled: true, label: "T" } : undefined;
    }
    return { ...doc, _data_db: dataDb };
  };
  const sections = (root) =>
    [...root.querySelectorAll("fieldset.config-group")].filter((el) =>
      el.querySelector(":scope > legend")?.textContent.startsWith("Database"),
    );
  const notes = (root) => sections(root).map((el) => el.querySelector(".config-group__note")?.textContent ?? null);

  /** The routes of the sensor `loaded`: a PATCH answers with the patched document and the next revision ("r2", ...). */
  const patchRoutes = (loaded, overrides = {}) => {
    let current = loaded;
    let revision = 1;
    return sensorRoutes(loaded, {
      ...overrides,
      [url]: (requestUrl, init) => {
        if (init.method === "PATCH") {
          revision += 1;
          current = { ...current, ...JSON.parse(init.body), _revision: `r${revision}` };
        }
        return jsonResponse(current);
      },
    });
  };
  const patchesOf = (fetchFn) =>
    fetchFn.calls
      .filter((call) => call.init.method === "PATCH")
      .map((call) => [call.init.headers["If-Match"], JSON.parse(call.init.body)]);

  it("warns about the stored data of a sensor when deleting it and disables it instead if asked", async () => {
    const fetchFn = fakeFetch(patchRoutes({ ...sensor(), _revision: "r1" }));
    const questions = [];
    let answer = ALTERNATIVE;
    const location = fakeLocation("/config/x/");
    const confirmDelete = async (content) => questions.push(content) && answer;
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn, location, document, confirmDelete });
    assert.equal(root.querySelector("[name=enabled]").checked, true);
    assert.equal(await state.requests.remove(), false);
    assert.equal(questions[0].alternative, "Disable sensor");
    assert.match(questions[0].note, /disable the sensor\.$/);
    // Only "Enabled" is saved, with the revision the edits started from
    assert.deepEqual(patchesOf(fetchFn), [['"r1"', { enabled: false }]]);
    assert.equal(
      fetchFn.calls.some((call) => call.init.method === "DELETE"),
      false,
    );
    assert.equal(state.doc.enabled, false);
    assert.equal(root.querySelector("[name=enabled]").checked, false);
    assert.equal(JSON.parse(state.json.preview.textContent).enabled, false);
    assert.equal(state.status.textContent, "Sensor disabled");
    assert.equal(state.saveButton.disabled, false);
    assert.deepEqual(location.replaced, []);
    // Nothing is left to save
    assert.equal(await state.requests.save(), null);
    assert.equal(state.status.textContent, "No changes to save");
    // Disabled now: the warning stays, without the button
    answer = null;
    assert.equal(await state.requests.remove(), false);
    assert.equal("alternative" in questions[1], false);
    assert.match(questions[1].note, /keep the disabled sensor\.$/);
  });

  it("asks plainly before deleting a sensor without stored data", async () => {
    const stored = "/api/config/stored-data/";
    const questions = [];
    const confirmDelete = async (content) => questions.push(content) && null;
    for (const answer of [{ stored: { [TF_ID]: false } }, { stored: { [TF_ID]: true } }, { stored: null }]) {
      const fetchFn = fakeFetch(patchRoutes({ ...sensor(), _revision: "r1" }, { [stored]: answer }));
      const state = await mount(page("tinkerforge-sensors", TF_ID), { fetchFn, document, confirmDelete });
      await state.requests.remove();
      const call = fetchFn.calls.at(-1);
      assert.deepEqual([call.url, call.init.method, JSON.parse(call.init.body)], [stored, "POST", { ids: [TF_ID] }]);
    }
    // Without data: no warning and nothing to disable. With data, or not known: both
    assert.deepEqual(
      questions.map((content) => [content.note !== undefined, content.alternative]),
      [
        [false, undefined],
        [true, "Disable sensor"],
        [true, "Disable sensor"],
      ],
    );
  });

  it("keeps the other edits unsaved when it disables a sensor instead", async () => {
    const fetchFn = fakeFetch(patchRoutes({ ...sensor(), _revision: "r1" }));
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn, document, confirmDelete: async () => ALTERNATIVE });
    type(root.querySelector("[name=label]"), "Renamed");
    assert.equal(await state.requests.remove(), false);
    assert.deepEqual(patchesOf(fetchFn), [['"r1"', { enabled: false }]]);
    // The edit is still in the form, and is what Save sends: with the revision of the disabled sensor
    assert.equal(root.querySelector("[name=label]").value, "Renamed");
    assert.equal(root.querySelector("[name=enabled]").checked, false);
    assert.equal(JSON.parse(state.json.preview.textContent).label, "Renamed");
    assert.equal((await state.requests.save()).label, "Renamed");
    assert.deepEqual(patchesOf(fetchFn)[1], ['"r2"', { label: "Renamed" }]);
    assert.equal(state.doc.enabled, false);
  });

  it("disables a sensor instead from the raw JSON, unless it cannot be parsed", async () => {
    const fetchFn = fakeFetch(patchRoutes({ ...sensor(), _revision: "r1" }));
    const state = await mount(page("tinkerforge-sensors", TF_ID), {
      fetchFn,
      document,
      confirmDelete: async () => ALTERNATIVE,
    });
    state.setRaw(true);
    const json = JSON.parse(state.json.rawInput.value);
    state.json.rawInput.value = "{";
    assert.equal(await state.requests.remove(), false);
    assert.equal(state.json.rawError.hidden, false);
    assert.deepEqual(patchesOf(fetchFn), []);
    // The edits of the raw JSON are not saved: they stay in the raw JSON, which shows the sensor as disabled
    state.json.rawInput.value = JSON.stringify({ ...json, label: "Renamed" });
    assert.equal(await state.requests.remove(), false);
    assert.deepEqual(patchesOf(fetchFn), [['"r1"', { enabled: false }]]);
    assert.equal(state.json.rawInput.hidden, false);
    assert.deepEqual(JSON.parse(state.json.rawInput.value), { ...json, label: "Renamed", enabled: false });
    await state.requests.save();
    assert.deepEqual(patchesOf(fetchFn)[1], ['"r2"', { label: "Renamed" }]);
  });

  it("shows why a sensor could not be disabled instead, and merges a newer version", async () => {
    const loaded = { ...sensor(), _revision: "r1" };
    const theirs = { ...loaded, label: "Theirs", _revision: "r5" };
    let stored = loaded;
    const answers = [
      jsonResponse({ error: "The configuration database is unavailable." }, 503),
      jsonResponse({ error: "Changed by someone else.", details: { document: theirs, changed_by: "bob" } }, 412),
    ];
    const fetchFn = fakeFetch(
      sensorRoutes(loaded, {
        [url]: (requestUrl, init) => (init.method === "PATCH" ? answers.shift() : jsonResponse(stored)),
      }),
    );
    const root = page("tinkerforge-sensors", TF_ID);
    const state = await mount(root, { fetchFn, document, confirmDelete: async () => ALTERNATIVE });
    assert.equal(await state.requests.remove(), false);
    assert.equal(state.alert.textContent, "The configuration database is unavailable.");
    assert.equal(root.querySelector("[name=enabled]").checked, true);
    assert.equal(state.saveButton.disabled, false);
    // Someone saved first: their version is shown, the sensor is still enabled
    stored = theirs;
    assert.equal(await state.requests.remove(), false);
    await tick();
    assert.equal(root.querySelector("[name=label]").value, "Theirs");
    assert.equal(state.doc._revision, "r5");
    assert.equal(root.querySelector("[name=enabled]").checked, true);
    assert.match(state.status.textContent, /^Updated by bob/);
  });

  describe("database sections changed by someone else", () => {
    const labels = (root) => sections(root).map((el) => el.querySelector("[name=label]"));

    /** Mount the editor. `change(edit)`: bob saves the sensor, `edit` changes the first channel. */
    async function editor() {
      const loaded = { ...sensor({ ...AVAILABLE, revision: "1" }), _revision: "r1" };
      let stored = loaded;
      const root = page("tinkerforge-sensors", TF_ID);
      const routesOf = sensorRoutes(loaded, { [url]: () => jsonResponse(stored) });
      const state = await mount(root, { fetchFn: fakeFetch(routesOf), document });
      let revision = 1;
      const change = async (edit) => {
        revision += 1;
        const [first, ...others] = stored.channels;
        stored = { ...stored, channels: [{ ...first, ...edit }, ...others], _revision: `r${revision}` };
        if (edit.database) {
          stored._data_db = { ...AVAILABLE, revision: String(revision), changed_by: "bob" };
        }
        // The change stream knows the document of the configuration database only
        const { _data_db: _status, ...bare } = structuredClone(stored);
        bare.channels.forEach((channel) => delete channel.database);
        state.changes.onChange({ op: "update", slug: "tinkerforge-sensors", id: TF_ID, document: bare, user: "bob" });
        if (edit.database) {
          await state.changes.onRows(TF_ID);
        }
      };
      return { root, state, change };
    }

    it("shows them if they were not edited here", async () => {
      const { root, state, change } = await editor();
      type(root.querySelector("[name=description]"), "Mine");
      await change({ database: { enabled: true, label: "Theirs" } });
      assert.equal(labels(root)[0].value, "Theirs");
      assert.equal(root.querySelector("[name=description]").value, "Mine");
      assert.equal(state.changes.conflicts.size, 0);
    });

    it("asks if they were edited here, too", async () => {
      const { root, state, change } = await editor();
      type(labels(root)[0], "Mine");
      await change({ database: { enabled: true, label: "Theirs" } });
      assert.deepEqual([...state.changes.conflicts.keys()], ["channels"]);
      assert.equal(state.saveButton.disabled, true);
      assert.equal(labels(root)[0].value, "Mine");
      click(root.querySelector(".config-use-theirs"));
      assert.equal(labels(root)[0].value, "Theirs");
      assert.equal(state.hasChanges(), false);
      // Both set the same value
      type(labels(root)[0], "Same");
      await change({ database: { enabled: true, label: "Same" } });
      assert.equal(state.changes.conflicts.size, 0);
      assert.equal(labels(root)[0].value, "Same");
    });

    it("shows them at once if a script changed them without the sensor", async () => {
      const versionOf = (label, revision, user = null) => {
        const doc = { ...sensor({ ...AVAILABLE, revision, changed_by: user }), _revision: "r1" };
        doc.channels[0].database.label = label;
        return doc;
      };
      let stored = versionOf("T", "a");
      let requests = 0;
      const answer = () => {
        requests += 1;
        return jsonResponse(stored);
      };
      const root = page("tinkerforge-sensors", TF_ID);
      const socket = new FakeLiveSocket();
      const fetchFn = fakeFetch(sensorRoutes(stored, { [url]: answer }));
      const state = await mount(root, { fetchFn, document, socket });
      const rows = async (id) => {
        requests = 0;
        socket.emit(CONFIG_CHANGES, "rows", { id });
        await tick();
        return requests;
      };
      stored = versionOf("Script", "b");
      assert.equal(await rows("00000000-0000-0000-0000-000000000001"), 0, "another sensor");
      assert.equal(await rows(TF_ID), 1);
      assert.equal(labels(root)[0].value, "Script");
      assert.match(state.status.textContent, /^Updated by someone at /);
      // Saved with the web interface: the rows arrived before the change of the document
      stored = versionOf("Bob", "bob", "bob");
      await rows(TF_ID);
      assert.match(state.status.textContent, /^Updated by bob at /);
      // Changes of any sensor may have been missed
      stored = versionOf("Missed", "c");
      assert.equal(await rows(null), 1);
      assert.equal(labels(root)[0].value, "Missed");
      state.changes.markDeleted("bob", null);
      assert.equal(await rows(TF_ID), 0, "deleted");
    });

    it("asks if a script changed them without the sensor", async () => {
      const loaded = { ...sensor({ ...AVAILABLE, revision: "a" }), _revision: "r1" };
      const [first, ...others] = loaded.channels;
      const theirs = {
        ...loaded,
        channels: [{ ...first, database: { enabled: true, label: "Script" } }, ...others],
        _data_db: { ...AVAILABLE, revision: "b" },
      };
      let stored = loaded;
      const sent = [];
      const answer = (requestUrl, init) => {
        if (init.method !== "PATCH") {
          return jsonResponse(stored);
        }
        const body = JSON.parse(init.body);
        sent.push(body);
        return body._data_db.revision === stored._data_db.revision
          ? jsonResponse({ ...stored, ...body, _data_db: { ...AVAILABLE, revision: "c" }, _revision: "r2" })
          : jsonResponse({ error: "Changed", details: { document: stored, changed_by: null } }, 412);
      };
      const root = page("tinkerforge-sensors", TF_ID);
      const state = await mount(root, { fetchFn: fakeFetch(sensorRoutes(loaded, { [url]: answer })), document });
      stored = theirs;
      type(labels(root)[0], "Mine");
      await state.requests.save();
      await tick();
      assert.deepEqual([...state.changes.conflicts.keys()], ["channels"]);
      assert.equal(state.saveButton.disabled, true);
      click(root.querySelector(".config-keep-mine"));
      await state.requests.save();
      assert.deepEqual(
        sent.map((body) => [body._data_db.revision, body.channels[0].database.label]),
        [
          ["a", "Mine"],
          ["b", "Mine"],
        ],
      );
      assert.equal(state.doc._data_db.revision, "c");
    });

    it("keeps an edited section while the others change something else", async () => {
      const { root, state, change } = await editor();
      type(labels(root)[0], "Mine");
      await change({});
      assert.equal(state.doc._revision, "r2");
      assert.equal(state.changes.conflicts.size, 0);
      assert.equal(state.form.read().value.channels[0].database.label, "Mine");
    });
  });

  it("locks the database sections while the database is offline, keeping their values", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const socket = new FakeLiveSocket();
    const state = await mount(root, { fetchFn: fakeFetch(sensorRoutes(sensor())), document, socket });
    assert.ok(socket.streams.includes("datadb"));
    assert.ok(sections(root).length > 0);
    socket.update("datadb", ONLINE);
    assert.equal(state.databases.dataDbAlert.hidden, true);
    assert.ok(sections(root).every((el) => !el.disabled));

    // The text for users who are no admins
    socket.update("datadb", { ...OFFLINE, reason: null, message: "Down." });
    assert.match(state.databases.dataDbAlert.textContent, /^Down\./);
    assert.ok(notes(root).every((text) => text.startsWith("Down.")));

    socket.update("datadb", OFFLINE);
    assert.equal(state.databases.dataDbAlert.hidden, false);
    assert.match(
      state.databases.dataDbAlert.textContent,
      /The sensor data database is offline. Updating it is locked until it is back/,
    );
    assert.ok(sections(root).every((el) => el.disabled));
    assert.ok(
      notes(root).every(
        (text) => text === "The sensor data database is offline. Updating it is locked until it is back.",
      ),
    );
    assert.ok(sections(root).every((el) => el.title === "Locked until the database comes back online"));
    assert.ok(
      preview(root).channels.every((channel) => !("database" in channel)),
      "left out of the document",
    );

    socket.update("datadb", ONLINE);
    assert.equal(state.databases.dataDbAlert.hidden, true);
    assert.ok(sections(root).every((el) => !el.disabled));
    assert.ok(
      sections(root).every((el) => el.querySelector("input[type=text]").value === "T"),
      "values kept",
    );
    assert.ok(sections(root).every((el) => !el.hasAttribute("title")));

    // Read-only (e.g. a standby server, or the user may not write): locked with the reason
    socket.update("datadb", {
      state: "read-only",
      connected: false,
      configured: true,
      reason: "Connected to a standby server.",
    });
    assert.equal(state.databases.dataDbAlert.hidden, false);
    assert.equal(
      state.databases.dataDbAlert.textContent,
      "The sensor data database is read-only: Connected to a standby server. Updating it is locked; " +
        "the other changes can still be saved.",
    );
    assert.ok(sections(root).every((el) => el.disabled));
    assert.ok(notes(root).every((text) => text === "The sensor data database is read-only. Updating it is locked."));
    assert.ok(sections(root).every((el) => el.title === "Locked while the database is read-only"));
    // Only admins get the reason
    socket.update("datadb", { state: "read-only", connected: false, configured: true, reason: null });
    assert.doesNotMatch(state.databases.dataDbAlert.textContent, /null|standby/);

    // The database is no longer configured
    socket.update("datadb", { state: "unconfigured", connected: false, configured: false, reason: null });
    assert.ok(notes(root).every((text) => text.startsWith("No sensor data database is configured.")));
    assert.ok(
      sections(root).every((el) => !el.hasAttribute("title")),
      "not waiting for the database",
    );
  });

  it("shows a label that another channel already uses at the label of the channel", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const message = 'The database label is already used by channel 1 of the Tinkerforge sensor "Bricklet".';
    const refused = {
      error: "The document is invalid.",
      details: [
        { type: "duplicate_label", loc: ["channels", 0, "database", "label"], msg: message, input: "lab101_pressure" },
      ],
    };
    const fetchFn = fakeFetch(
      sensorRoutes(null, {
        [url]: (requestUrl, init) => (init.method === "PATCH" ? jsonResponse(refused, 422) : jsonResponse(sensor())),
      }),
    );
    const state = await mount(root, { fetchFn, document });
    const label = sections(root)[0].querySelector("input[type=text]");
    type(label, "lab101_pressure");
    assert.equal(await state.requests.save(), null);
    assert.equal(label.getAttribute("aria-invalid"), "true");
    assert.equal(label.closest(".field").querySelector(".field__error").textContent, message);
    assert.equal(root.querySelectorAll("[aria-invalid=true]").length, 1);
    assert.deepEqual(
      [...state.summary.querySelectorAll("li")].map((li) => li.textContent),
      [`channels.0.database.label: ${message}`],
    );
  });

  it("warns while the configuration database is read-only, only if the user may edit", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const socket = new FakeLiveSocket();
    const state = await mount(root, { fetchFn: fakeFetch(sensorRoutes(sensor())), document, socket });
    assert.equal(state.databases.configDbAlert.hidden, true);
    socket.update("configdb", {
      state: "read-only",
      connected: false,
      reason: "Connected to a secondary member of a replica set.",
    });
    assert.equal(state.databases.configDbAlert.hidden, false);
    assert.equal(
      state.databases.configDbAlert.textContent,
      "The configuration database is read-only: Connected to a secondary member of a replica set. " +
        "Changes cannot be saved.",
    );
    // Only admins get the reason
    socket.update("configdb", { state: "read-only", connected: false, reason: null });
    assert.doesNotMatch(state.databases.configDbAlert.textContent, /null|secondary/);
    socket.update("configdb", { state: "connected", connected: true, reason: null });
    assert.equal(state.databases.configDbAlert.hidden, true);
    // Viewers cannot save anyway
    const viewer = new FakeLiveSocket();
    await mount(page("tinkerforge-sensors", TF_ID, { canEdit: "false" }), {
      fetchFn: fakeFetch(sensorRoutes(sensor())),
      document,
      socket: viewer,
    });
    assert.equal(viewer.streams.includes("configdb"), false);
  });

  it("hides the error of a failed save once the configuration database is writable again", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const socket = new FakeLiveSocket();
    const doc = sensor();
    const refused = () => jsonResponse({ error: "The configuration database is read-only." }, 503);
    const fetchFn = fakeFetch(
      sensorRoutes(doc, { [url]: (requestUrl, init) => (init.method === "PATCH" ? refused() : jsonResponse(doc)) }),
    );
    const state = await mount(root, { fetchFn, document, socket });
    type(root.querySelector("[name=label]"), "Renamed");
    socket.update("configdb", { state: "read-only", connected: false, reason: "Secondary." });
    await state.requests.save();
    assert.equal(state.alert.hidden, false);
    // Lost and back as a writable database: the error is outdated, the read-only warning too
    socket.update("configdb", { state: "disconnected", connected: false, reason: null });
    assert.equal(state.alert.hidden, false);
    socket.update("configdb", { state: "connected", connected: true, reason: null });
    assert.equal(state.alert.hidden, true);
    assert.equal(state.databases.configDbAlert.hidden, true);
    // A save that fails while the database stays writable keeps its error on repeated statuses
    await state.requests.save();
    socket.update("configdb", { state: "connected", connected: true, reason: null });
    assert.equal(state.alert.hidden, false);
  });

  it("asks to save or reload when the database is back after the sensor was read without it", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const socket = new FakeLiveSocket();
    const unavailable = { available: false, configured: true, reason: "connection refused" };
    const state = await mount(root, { fetchFn: fakeFetch(sensorRoutes(sensor(unavailable))), document, socket });
    assert.ok(
      notes(root).every(
        (text) =>
          text ===
          "The sensor data database is unavailable (connection refused). The database settings cannot be changed now.",
      ),
    );
    socket.update("datadb", ONLINE);
    assert.ok(sections(root).every((el) => el.disabled));
    assert.ok(
      notes(root).every(
        (text) =>
          text === "The sensor data database is online again. Save or reload the page to edit the database settings.",
      ),
    );
    assert.ok(
      sections(root).every((el) => !el.hasAttribute("title")),
      "back online",
    );
    assert.equal(state.databases.dataDbAlert.hidden, true, "nothing to lose");
    // Not configured when the sensor was read: the database comes back with the settings
    const unconfigured = { available: false, configured: false, reason: "No host" };
    const other = await mount(page("tinkerforge-sensors", TF_ID), {
      fetchFn: fakeFetch(sensorRoutes(sensor(unconfigured))),
      document,
      socket,
    });
    socket.update("datadb", ONLINE);
    assert.equal(other.databases.dataDb.configured, false);
  });

  it("leaves the database sections out of the JSON, keeping them while editing it raw", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const loaded = sensor();
    const fetchFn = fakeFetch(
      sensorRoutes(loaded, {
        [url]: (requestUrl, init) => jsonResponse(init.method === "PATCH" ? { ...loaded, _revision: "r2" } : loaded),
      }),
    );
    const state = await mount(root, { fetchFn, document, socket: new FakeLiveSocket() });
    const edited = () => state.form.read().value.channels.filter((channel) => channel.database);
    sections(root)[0].querySelector("input[type=checkbox]").click();
    assert.deepEqual(
      edited().map((channel) => channel.database),
      [{ enabled: false, label: "T" }],
    );
    assert.ok(
      preview(root).channels.every((channel) => !("database" in channel)),
      "not in the preview",
    );

    state.setRaw(true);
    const raw = JSON.parse(state.json.rawInput.value);
    assert.ok(
      raw.channels.every((channel) => !("database" in channel)),
      "not in the raw JSON",
    );
    raw.channels[0].unit = "K";
    state.json.rawInput.value = JSON.stringify(raw);
    assert.equal(state.setRaw(false), true);
    // The edited section and the unchanged ones are kept
    assert.deepEqual(
      edited().map((channel) => channel.database),
      [{ enabled: false, label: "T" }],
    );
    assert.equal(state.form.read().value.channels[0].unit, "K");
    assert.ok(sections(root).every((el) => el.querySelector("input[type=text]").value === "T"));
    assert.deepEqual(
      sections(root)
        .map((el) => el.querySelector("input[type=checkbox]").checked)
        .filter((checked) => !checked).length,
      1,
    );

    await state.requests.save();
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    assert.deepEqual(
      JSON.parse(patch.init.body)
        .channels.filter((channel) => channel.database)
        .map((channel) => channel.database),
      [{ enabled: false, label: "T" }],
      "saved",
    );
  });

  it("shows the alert after saving while the database is offline", async () => {
    const root = page("tinkerforge-sensors", TF_ID);
    const socket = new FakeLiveSocket();
    const loaded = sensor();
    const fetchFn = fakeFetch(
      sensorRoutes(loaded, {
        [url]: (requestUrl, init) => jsonResponse(init.method === "PATCH" ? { ...loaded, _revision: "r2" } : loaded),
      }),
    );
    const state = await mount(root, { fetchFn, document, socket });
    socket.update("datadb", OFFLINE);
    state.setRaw(true);
    const raw = JSON.parse(state.json.rawInput.value);
    raw.channels[0].unit = "K";
    state.json.rawInput.value = JSON.stringify(raw);
    await state.requests.save();
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    assert.ok(
      JSON.parse(patch.init.body).channels.every((channel) => !("database" in channel)),
      "rows not changed",
    );
    assert.equal(state.databases.dataDbAlert.hidden, false);
  });

  it("does not watch the database for documents without channels or without a socket", async () => {
    const socket = new FakeLiveSocket();
    await mount(page("hosts", HOST_ID), { fetchFn: fakeFetch(routes()), document, socket });
    assert.deepEqual(socket.streams, ["configdb", "devices"], "no datadb");
    await mount(page("generic-sensors", GENERIC_ID), {
      fetchFn: fakeFetch(routes()),
      document,
      socket: new FakeLiveSocket(),
    });
    const state = await mount(page("tinkerforge-sensors", TF_ID), {
      fetchFn: fakeFetch(sensorRoutes(sensor())),
      document,
      socket: null,
    });
    assert.equal(state.databases.dataDbLive, null);
  });
});
