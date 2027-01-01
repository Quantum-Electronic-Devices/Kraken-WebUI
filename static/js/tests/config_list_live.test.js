import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { FLASH_TIME, GRAPH_DELAY, LIVE_HINT, mount, newestModification } from "../pages/config_list.js";
import { formatDateTime } from "../lib/format.js";
import { data, schema } from "./config_fixtures.js";
import { FakeLiveSocket, changeStream, fakeFetch, jsonResponse, tick } from "./helpers.js";

const SLUGS = ["hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"];
const T1 = "2026-12-07T13:02:00.000Z";
const T2 = "2026-12-07T13:05:00.000Z";
const T3 = "2026-12-07T14:41:00.000Z";

/** The server-rendered page: title, tabs and the mount element; `line` the attributes of the "Live" line. */
function page(slug = "hosts", { line = null } = {}) {
  document.body.replaceChildren();
  const head = document.createElement("div");
  head.className = "page-head";
  const title = document.createElement("div");
  const h1 = document.createElement("h1");
  h1.textContent = "Configuration";
  title.append(h1);
  if (line) {
    const el = document.createElement("p");
    el.id = "live-line";
    for (const [name, value] of Object.entries(line)) {
      el.setAttribute(name, value);
    }
    el.textContent = "Rendered by the server";
    title.append(el);
  }
  head.append(title);
  const tabs = document.createElement("nav");
  for (const item of SLUGS) {
    const tab = document.createElement("a");
    tab.className = "tabs__tab";
    tab.dataset.collection = item;
    if (item === slug) {
      tab.setAttribute("aria-current", "page");
    }
    tabs.append(tab);
  }
  const root = document.createElement("div");
  Object.assign(root.dataset, {
    slug,
    schemaUrl: "/api/config/schema/",
    collectionUrl: `/api/config/${slug}/`,
    configUrl: "/config/",
    topologyUrl: "/",
    graphUrl: "/api/topology/graph/",
  });
  document.body.append(head, tabs, root);
  return root;
}

/** Fake timers: run(kind) fires the pending timers of that delay. */
function timers() {
  const pending = [];
  return {
    pending,
    setTimeoutFn: (fn, delay) => pending.push({ fn, delay }),
    clearTimeoutFn: (id) => (pending[id - 1].cleared = true),
    run(delay) {
      for (const timer of pending.filter((item) => item.delay === delay && !item.cleared && !item.done)) {
        timer.done = true;
        timer.fn();
      }
    },
  };
}

async function list(slug = "hosts", { routes = {}, stream = true, window = undefined, line = null } = {}) {
  const fixture = data();
  const fetchFn = fakeFetch({
    "/api/config/schema/": schema(),
    "/api/topology/graph/": fixture.graph,
    ...Object.fromEntries(SLUGS.map((item) => [`/api/config/${item}/`, fixture.documents[item]])),
    ...routes,
  });
  const root = page(slug, { line });
  const timer = timers();
  const socket = new FakeLiveSocket();
  const collection = await mount(root, { fetchFn, document, socket: stream ? socket : null, ...timer, window });
  return {
    root,
    fetchFn,
    timer,
    collection,
    source: changeStream(socket),
    live: document.getElementById("live-line"),
  };
}

const labels = (root) => [...root.querySelectorAll("tbody .table__title")].map((node) => node.textContent);
const counts = () => [...document.querySelectorAll(".tabs__tab .count")].map((node) => node.textContent);
const flashed = (root) =>
  [...root.querySelectorAll(".config-row--flash .table__title")].map((node) => node.textContent);
const host = (index, extra = {}) => ({ ...data().documents.hosts.documents[index], _revision: "r2", ...extra });

afterEach(() => {
  document.body.replaceChildren();
});

describe("config list: live updates", () => {
  it("shows the live state under the title", async () => {
    const { source, live } = await list();
    assert.ok(source.subscribed);
    assert.equal(live.previousElementSibling.tagName, "H1");
    // The newest modification of the loaded documents
    assert.match(live.textContent, /^Live · last change 2026-11-2\d \d\d:\d\d$/);
    assert.equal(live.className, "live-line status-dot status-dot--ok");
    assert.equal(live.title, LIVE_HINT);
    source.emit("status", { live: false, reason: "MongoDB is not a replica set" });
    assert.equal(live.textContent, "Live updates unavailable");
    assert.equal(live.title, "MongoDB is not a replica set");
    assert.equal(live.className, "live-line status-dot status-dot--error");
    source.emit("status", { live: false });
    assert.equal(live.title, "");
    source.emit("status", { live: true });
    assert.equal(live.className, "live-line status-dot status-dot--ok");
  });

  it("starts with the state the server rendered the line with", async () => {
    const line = {
      class: "live-line status-dot status-dot--error",
      title: "MongoDB is down",
      "data-last-at": T1,
      "data-last-user": "carol",
    };
    const { source, live } = await list("hosts", { line });
    assert.equal(document.querySelectorAll("#live-line").length, 1);
    // Rendered again with the time in the time zone of the browser; no load moves the page
    assert.equal(live.textContent, "Live updates unavailable");
    assert.equal(live.title, "MongoDB is down");
    source.emit("status", { live: true });
    assert.equal(live.textContent, `Live · last change ${formatDateTime(T1)} by carol`);
    // A newer modification of a loaded document counts, too (who made it is not stored)
    const modified = await list("hosts", {
      line,
      routes: { "/api/config/hosts/": { documents: [host(0, { date_modified: T2 })] } },
    });
    modified.source.emit("status", { live: true });
    assert.equal(modified.live.textContent, `Live · last change ${formatDateTime(T2)}`);
  });

  it("shows a change made after the documents were loaded and before the changes were followed", async () => {
    let documents = [host(0)];
    const { root, source } = await list("hosts", {
      routes: { "/api/config/hosts/": () => jsonResponse({ documents }) },
    });
    documents = [host(0, { label: "AAA bench" })];
    source.emit("open");
    await tick();
    assert.deepEqual(labels(root), ["AAA bench"]);
  });

  it("applies updates, inserts and deletes and flashes the rows", async () => {
    const { root, source, live, timer } = await list();
    source.emit("status", { live: true });
    source.emit("change", {
      op: "update",
      slug: "hosts",
      id: host(0).id,
      document: host(0, { label: "AAA bench" }),
      revision: "r2",
      user: "alice",
      time: T1,
    });
    assert.deepEqual(labels(root), ["AAA bench", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"]);
    assert.deepEqual(flashed(root), ["AAA bench"]);
    assert.equal(live.textContent, `Live · last change ${formatDateTime(T1)} by alice`);
    const id = "11111111-2222-3333-4444-555555555555";
    source.emit("change", {
      op: "insert",
      slug: "hosts",
      id,
      document: { ...host(1), id, label: "New host" },
      revision: "r1",
      user: null,
      time: T2,
    });
    assert.deepEqual(flashed(root), ["AAA bench", "New host"]);
    assert.deepEqual(counts(), ["5", "1", "1", "2"]);
    assert.equal(live.textContent, `Live · last change ${formatDateTime(T2)} outside the web UI`);
    timer.run(FLASH_TIME);
    assert.deepEqual(flashed(root), []);
    source.emit("change", { op: "delete", slug: "hosts", id, document: null, revision: null, user: "bob", time: T3 });
    assert.deepEqual(flashed(root), []);
    assert.equal(labels(root).includes("New host"), false);
    assert.deepEqual(counts(), ["4", "1", "1", "2"]);
    assert.equal(live.textContent, `Live · last change ${formatDateTime(T3)} by bob`);
  });

  it("updates other collections, references and counts", async () => {
    const { root, source } = await list("generic-sensors");
    source.emit("change", {
      op: "update",
      slug: "hosts",
      id: host(0).id,
      document: host(0, { label: "Renamed host" }),
      user: "alice",
    });
    assert.equal(root.querySelector("tbody tr").cells[2].textContent, "Renamed host");
    assert.deepEqual(flashed(root), []);
    source.emit("change", {
      op: "delete",
      slug: "labnode-sensors",
      id: data().documents["labnode-sensors"].documents[0].id,
      user: "alice",
    });
    assert.deepEqual(counts(), ["4", "1", "1", "1"]);
    source.emit("change", { op: "insert", slug: "unknown", id: "x", document: { id: "x" }, user: "alice" });
    assert.deepEqual(counts(), ["4", "1", "1", "1"]);
  });

  it("shows new invalid documents", async () => {
    const { root, source } = await list();
    source.emit("change", {
      op: "update",
      slug: "hosts",
      id: host(0).id,
      document: host(0, { _invalid: [{ loc: ["port"], msg: "Bad" }] }),
      user: "alice",
    });
    assert.match(root.querySelector(".alert--warning").textContent, /port: Bad/);
  });

  it("reloads the sensors column of the hosts after changes", async () => {
    const { root, source, fetchFn, timer } = await list();
    const graphCalls = () => fetchFn.calls.filter((call) => call.url === "/api/topology/graph/").length;
    const sensor = data().documents["generic-sensors"].documents[0];
    source.emit("change", {
      op: "update",
      slug: "generic-sensors",
      id: sensor.id,
      document: { ...sensor, label: "x" },
      user: "alice",
    });
    source.emit("change", {
      op: "update",
      slug: "generic-sensors",
      id: sensor.id,
      document: { ...sensor, label: "y" },
      user: "alice",
    });
    assert.equal(graphCalls(), 1);
    timer.run(GRAPH_DELAY);
    await tick();
    assert.equal(graphCalls(), 2);
    assert.equal(root.querySelector("tbody tr").cells[6].textContent, "1");
    // Other pages do not load the graph
    const other = await list("generic-sensors");
    other.source.emit("change", {
      op: "update",
      slug: "generic-sensors",
      id: sensor.id,
      document: { ...sensor, label: "x" },
      user: "alice",
    });
    assert.equal(other.timer.pending.filter((item) => item.delay === GRAPH_DELAY).length, 0);
  });

  it("reloads everything on reset", async () => {
    let hosts = data().documents.hosts;
    const { root, source, fetchFn } = await list("hosts", {
      routes: { "/api/config/hosts/": () => (hosts ? jsonResponse(hosts) : jsonResponse({ error: "Down" }, 503)) },
    });
    hosts = { documents: [host(2)] };
    source.emit("reset", {});
    await tick();
    await tick();
    assert.deepEqual(labels(root), ["Prologix GPIB"]);
    assert.deepEqual(counts(), ["1", "1", "1", "2"]);
    hosts = null;
    source.emit("error");
    source.emit("open");
    await tick();
    assert.deepEqual(labels(root), ["Prologix GPIB"]);
    assert.equal(fetchFn.calls.filter((call) => call.url === "/api/config/hosts/").length, 3);
  });

  it("keeps the changes that arrive while everything is reloaded", async () => {
    let answer = null;
    const { root, source } = await list("hosts", {
      routes: {
        "/api/config/hosts/": () =>
          answer ? new Promise((resolve) => answer.push(resolve)) : jsonResponse(data().documents.hosts),
      },
    });
    answer = [];
    source.emit("reset", {});
    await tick();
    // The collection is read before the change, its answer arrives after the event
    const before = jsonResponse(data().documents.hosts);
    source.emit("change", { op: "update", slug: "hosts", id: host(2).id, document: host(2, { label: "Renamed" }) });
    source.emit("change", { op: "delete", slug: "hosts", id: host(0).id });
    source.emit("change", { op: "update", slug: "unknown", id: "x", document: { id: "x" } });
    answer.shift()(before);
    await tick();
    await tick();
    assert.equal(labels(root).includes("Renamed"), true);
    assert.equal(labels(root).length, data().documents.hosts.documents.length - 1);
    // A change after the reload is applied once
    answer = null;
    source.emit("change", { op: "delete", slug: "hosts", id: host(2).id });
    assert.equal(labels(root).includes("Renamed"), false);
  });

  it("reloads everything when the browser restores the page, e.g. after the back button", async () => {
    let hosts = data().documents.hosts;
    const win = new globalThis.window.EventTarget();
    const { root } = await list("hosts", { routes: { "/api/config/hosts/": () => jsonResponse(hosts) }, window: win });
    hosts = { documents: [host(2, { label: "Saved label" })] };
    win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    await tick();
    await tick();
    assert.deepEqual(labels(root), ["Saved label"]);
  });

  it("works without stream and without page title", async () => {
    const { live, source } = await list("hosts", { stream: false });
    assert.equal(source.subscribed, false);
    assert.match(live.textContent, /^Live · last change /);
    document.querySelector(".page-head").remove();
    const root = page("hosts");
    document.querySelector(".page-head").remove();
    await mount(root, {
      fetchFn: fakeFetch({ "/api/config/schema/": schema(), "/api/config/hosts/": data().documents.hosts }),
      document,
      socket: null,
    });
    assert.equal(document.getElementById("live-line"), null);
  });

  it("takes the time of the browser for a change without time, and uses no interval timer", async () => {
    const root = page("tinkerforge-sensors");
    const fixture = data();
    const fetchFn = fakeFetch({
      "/api/config/schema/": schema(),
      ...Object.fromEntries(SLUGS.map((item) => [`/api/config/${item}/`, fixture.documents[item]])),
    });
    const socket = new FakeLiveSocket();
    const original = globalThis.setInterval;
    globalThis.setInterval = () => assert.fail("no interval timer");
    try {
      await mount(root, { fetchFn, document, socket, setTimeoutFn: () => 0 });
    } finally {
      globalThis.setInterval = original;
    }
    const sensor = fixture.documents["tinkerforge-sensors"].documents[0];
    changeStream(socket).emit("change", {
      op: "update",
      slug: "tinkerforge-sensors",
      id: sensor.id,
      document: sensor,
      user: "alice",
    });
    assert.match(
      document.getElementById("live-line").textContent,
      /^Live · last change \d{4}-\d\d-\d\d \d\d:\d\d by alice$/,
    );
  });

  it("finds the newest modification of the loaded documents", () => {
    assert.equal(newestModification({}), null);
    assert.equal(newestModification({ hosts: [{ date_modified: null }, { date_modified: "nonsense" }] }), null);
    const store = { hosts: [{ date_modified: T1 }, { date_modified: T3 }], sensors: [{ date_modified: T2 }, {}] };
    assert.deepEqual(newestModification(store), { at: T3, user: null, outside: false });
  });
});
