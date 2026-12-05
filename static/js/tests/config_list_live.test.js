import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { FLASH_TIME, GRAPH_DELAY, LIVE_REFRESH, liveText, mount } from "../pages/config_list.js";
import { data, schema } from "./config_fixtures.js";
import { FakeEventSource, fakeFetch, jsonResponse, tick } from "./helpers.js";

const SLUGS = ["hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"];
const NOW = 1_800_000_000_000;

/** The server-rendered page: title, tabs and the mount element. */
function page(slug = "hosts", { stream = true } = {}) {
  document.body.replaceChildren();
  const head = document.createElement("div");
  head.className = "page-head";
  const title = document.createElement("div");
  const h1 = document.createElement("h1");
  h1.textContent = "Configuration";
  title.append(h1);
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
  if (stream) {
    root.dataset.streamUrl = "/api/config/stream/";
  }
  document.body.append(head, tabs, root);
  return root;
}

/** Fake timers: run(kind) fires the pending timers of that delay. */
function timers() {
  const pending = [];
  const intervals = [];
  return {
    pending,
    intervals,
    setTimeoutFn: (fn, delay) => pending.push({ fn, delay }),
    clearTimeoutFn: (id) => (pending[id - 1].cleared = true),
    setIntervalFn: (fn, delay) => intervals.push({ fn, delay }),
    run(delay) {
      for (const timer of pending.filter((item) => item.delay === delay && !item.cleared && !item.done)) {
        timer.done = true;
        timer.fn();
      }
    },
  };
}

async function list(slug = "hosts", { routes = {}, stream = true, window = undefined } = {}) {
  const fixture = data();
  const fetchFn = fakeFetch({
    "/api/config/schema/": schema(),
    "/api/topology/graph/": fixture.graph,
    ...Object.fromEntries(SLUGS.map((item) => [`/api/config/${item}/`, fixture.documents[item]])),
    ...routes,
  });
  const root = page(slug, { stream });
  const clock = { now: NOW };
  const timer = timers();
  const collection = await mount(root, { fetchFn, document, EventSourceClass: FakeEventSource, now: () => clock.now, ...timer, window });
  return { root, fetchFn, clock, timer, collection, source: FakeEventSource.instances.at(-1), live: document.querySelector(".config-live") };
}

const labels = (root) => [...root.querySelectorAll("tbody .table__title")].map((node) => node.textContent);
const counts = () => [...document.querySelectorAll(".tabs__tab .count")].map((node) => node.textContent);
const flashed = (root) => [...root.querySelectorAll(".config-row--flash .table__title")].map((node) => node.textContent);
const host = (index, extra = {}) => ({ ...data().documents.hosts.documents[index], _revision: "r2", ...extra });

afterEach(() => {
  FakeEventSource.instances = [];
  document.body.replaceChildren();
});

describe("config list: live updates", () => {
  it("shows the live state under the title", async () => {
    const { source, live, timer } = await list();
    assert.equal(source.url, "/api/config/stream/");
    assert.equal(live.previousElementSibling.tagName, "H1");
    assert.equal(live.hidden, true);
    source.emit("status", { live: true });
    assert.equal(live.textContent, "Live");
    assert.equal(live.className, "config-live status-dot status-dot--ok");
    assert.equal(live.title, "Changes are written to MongoDB. The running Kraken nodes pick them up immediately.");
    source.emit("status", { live: false, reason: "MongoDB is not a replica set" });
    assert.equal(live.textContent, "Live updates unavailable");
    assert.equal(live.title, "MongoDB is not a replica set");
    assert.equal(live.className, "config-live status-dot");
    source.emit("status", { live: false });
    assert.equal(live.title, "");
    assert.deepEqual(
      timer.intervals.map((item) => item.delay),
      [LIVE_REFRESH],
    );
  });

  it("applies updates, inserts and deletes and flashes the rows", async () => {
    const { root, source, live, clock, timer } = await list();
    source.emit("status", { live: true });
    source.emit("change", { op: "update", slug: "hosts", id: host(0).id, document: host(0, { label: "AAA bench" }), revision: "r2", user: "alice", time: "" });
    assert.deepEqual(labels(root), ["AAA bench", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"]);
    assert.deepEqual(flashed(root), ["AAA bench"]);
    assert.equal(live.textContent, "Live · updated by alice just now");
    const id = "11111111-2222-3333-4444-555555555555";
    source.emit("change", { op: "insert", slug: "hosts", id, document: { ...host(1), id, label: "New host" }, revision: "r1", user: null });
    assert.deepEqual(flashed(root), ["AAA bench", "New host"]);
    assert.deepEqual(counts(), ["5", "1", "1", "2"]);
    assert.equal(live.textContent, "Live · updated outside the web UI just now");
    timer.run(FLASH_TIME);
    assert.deepEqual(flashed(root), []);
    source.emit("change", { op: "delete", slug: "hosts", id, document: null, revision: null, user: "bob" });
    assert.deepEqual(flashed(root), []);
    assert.equal(labels(root).includes("New host"), false);
    assert.deepEqual(counts(), ["4", "1", "1", "2"]);
    clock.now += 5 * 60_000;
    timer.intervals[0].fn();
    assert.equal(live.textContent, "Live · updated by bob 5 minutes ago");
  });

  it("updates other collections, references and counts", async () => {
    const { root, source } = await list("generic-sensors");
    source.emit("change", { op: "update", slug: "hosts", id: host(0).id, document: host(0, { label: "Renamed host" }), user: "alice" });
    assert.equal(root.querySelector("tbody tr").cells[2].textContent, "Renamed host");
    assert.deepEqual(flashed(root), []);
    source.emit("change", { op: "delete", slug: "labnode-sensors", id: data().documents["labnode-sensors"].documents[0].id, user: "alice" });
    assert.deepEqual(counts(), ["4", "1", "1", "1"]);
    source.emit("change", { op: "insert", slug: "unknown", id: "x", document: { id: "x" }, user: "alice" });
    assert.deepEqual(counts(), ["4", "1", "1", "1"]);
  });

  it("shows new invalid documents", async () => {
    const { root, source } = await list();
    source.emit("change", { op: "update", slug: "hosts", id: host(0).id, document: host(0, { _invalid: [{ loc: ["port"], msg: "Bad" }] }), user: "alice" });
    assert.match(root.querySelector(".alert--warning").textContent, /port: Bad/);
  });

  it("reloads the sensors column of the hosts after changes", async () => {
    const { root, source, fetchFn, timer } = await list();
    const graphCalls = () => fetchFn.calls.filter((call) => call.url === "/api/topology/graph/").length;
    const sensor = data().documents["generic-sensors"].documents[0];
    source.emit("change", { op: "update", slug: "generic-sensors", id: sensor.id, document: { ...sensor, label: "x" }, user: "alice" });
    source.emit("change", { op: "update", slug: "generic-sensors", id: sensor.id, document: { ...sensor, label: "y" }, user: "alice" });
    assert.equal(graphCalls(), 1);
    timer.run(GRAPH_DELAY);
    await tick();
    assert.equal(graphCalls(), 2);
    assert.equal(root.querySelector("tbody tr").cells[5].textContent, "1");
    // Other pages do not load the graph
    const other = await list("generic-sensors");
    other.source.emit("change", { op: "update", slug: "generic-sensors", id: sensor.id, document: { ...sensor, label: "x" }, user: "alice" });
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
    const { timer, live } = await list("hosts", { stream: false });
    assert.equal(FakeEventSource.instances.length, 0);
    assert.equal(timer.intervals.length, 0);
    assert.equal(live.hidden, true);
    document.querySelector(".page-head").remove();
    const root = page("hosts");
    document.querySelector(".page-head").remove();
    await mount(root, {
      fetchFn: fakeFetch({ "/api/config/schema/": schema(), "/api/config/hosts/": data().documents.hosts }),
      document,
      EventSourceClass: undefined,
    });
    assert.equal(document.querySelector(".config-live"), null);
  });

  it("uses the browser clock and timers by default", async () => {
    const root = page("tinkerforge-sensors");
    const fixture = data();
    const fetchFn = fakeFetch({
      "/api/config/schema/": schema(),
      ...Object.fromEntries(SLUGS.map((item) => [`/api/config/${item}/`, fixture.documents[item]])),
    });
    const intervals = [];
    const original = globalThis.setInterval;
    globalThis.setInterval = (fn, delay) => intervals.push(delay);
    try {
      await mount(root, { fetchFn, document, EventSourceClass: FakeEventSource, setTimeoutFn: () => 0 });
    } finally {
      globalThis.setInterval = original;
    }
    const sensor = fixture.documents["tinkerforge-sensors"].documents[0];
    FakeEventSource.instances.at(-1).emit("change", { op: "update", slug: "tinkerforge-sensors", id: sensor.id, document: sensor, user: "alice" });
    assert.equal(document.querySelector(".config-live").textContent, "Live · updated by alice just now");
    assert.deepEqual(intervals, [LIVE_REFRESH]);
  });

  it("describes the live state", () => {
    assert.equal(liveText({ live: false }, { user: "a", at: 0 }, 0), "Live updates unavailable");
    assert.equal(liveText({ live: true }, null, 0), "Live");
    assert.equal(liveText({ live: true }, { user: "a", at: 0 }, 2 * 3_600_000), "Live · updated by a 2 hours ago");
  });
});
