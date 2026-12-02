import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { autoMount, firstProblem, mount, renderTable, setTabCounts } from "../pages/config_list.js";
import { NODE_ID, collectionOf, data, documentsOf, schema } from "./config_fixtures.js";
import { fakeFetch, jsonResponse } from "./helpers.js";
import { hostSensors, sensorsCell, withSensorsColumn } from "../config/sensors.js";

const SLUGS = ["hosts", "generic-sensors", "tinkerforge-sensors", "labnode-sensors"];

/** The server-rendered page: tabs and the mount element. */
function page(slug = "hosts", canEdit = "true") {
  document.body.replaceChildren();
  const tabs = document.createElement("nav");
  tabs.className = "tabs";
  for (const item of SLUGS) {
    const tab = document.createElement("a");
    tab.className = "tabs__tab";
    tab.dataset.collection = item;
    tab.textContent = item;
    if (item === slug) {
      tab.setAttribute("aria-current", "page");
    }
    tabs.append(tab);
  }
  const root = document.createElement("div");
  root.id = "config-list";
  Object.assign(root.dataset, {
    slug,
    schemaUrl: "/api/config/schema/",
    collectionUrl: `/api/config/${slug}/`,
    configUrl: "/config/",
    topologyUrl: "/",
    graphUrl: "/api/topology/graph/",
    canEdit,
  });
  document.body.append(tabs, root);
  return root;
}

function routes(overrides = {}) {
  const fixture = data();
  return {
    "/api/config/schema/": schema(),
    "/api/topology/graph/": fixture.graph,
    ...Object.fromEntries(SLUGS.map((slug) => [`/api/config/${slug}/`, fixture.documents[slug]])),
    ...overrides,
  };
}

const rows = (root) => [...root.querySelectorAll("tbody tr")];
const counts = () => [...document.querySelectorAll(".tabs__tab .count")].map((node) => node.textContent);

afterEach(() => document.body.replaceChildren());

describe("config list page", () => {
  it("renders the hosts with the generated columns", async () => {
    const root = page("hosts");
    const fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.deepEqual([...root.querySelectorAll("th")].map((th) => th.textContent), ["Label", "Driver", "Address", "Kraken node", "Reconnect interval", "Sensors", "Enabled", "Modified", "Actions"]);
    const labels = rows(root).map((row) => row.querySelector(".table__title").textContent);
    assert.deepEqual(labels, ["DMM lab 101", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"]);
    const [dmm, bus, gpib] = rows(root);
    assert.equal(dmm.querySelector(".table__title").getAttribute("href"), `/config/hosts/${documentsOf("hosts")[0].id}/`);
    assert.equal(dmm.querySelector(".table__sub").textContent, documentsOf("hosts")[0].description);
    assert.equal(gpib.cells[2].textContent, "192.168.1.40:1234 · pad 22");
    assert.equal(dmm.cells[3].querySelector("[title]").title, NODE_ID);
    // The disabled, unassigned host
    assert.equal(bus.className, "is-disabled");
    assert.equal(bus.querySelector(".tag").className, "tag tag--disabled");
    assert.equal(bus.cells[3].textContent, "Any node");
    assert.match(bus.cells[3].querySelector(".warning-icon").title, /^Unassigned/);
    assert.equal(bus.cells[6].textContent, "No");
    // Sensors: a generic host counts its sensors, Tinkerforge and LabNode hosts match them by UID
    const tinkerforge = rows(root)[3];
    assert.deepEqual(rows(root).map((row) => row.cells[5].textContent), ["1", "by UID", "0", "by UID"]);
    assert.equal(bus.cells[5].querySelector(".muted").title, "Sensors are matched by UID at runtime");
    assert.equal(tinkerforge.cells[5].className, "config-sensors");
    assert.equal(dmm.querySelector(".tag").className, "tag");
    const actions = [...dmm.querySelectorAll(".table__actions a")];
    assert.deepEqual(actions.map((a) => a.textContent), ["Edit", "Show in graph"]);
    assert.equal(actions[1].getAttribute("href"), `/?collection=hosts&id=${documentsOf("hosts")[0].id}`);
    assert.equal(root.querySelector(".alert"), null);
    assert.deepEqual(counts(), ["4", "1", "1", "2"]);
    assert.equal(document.querySelector("[aria-current=page] .count").className, "count count--current");
    // The current collection is fetched once
    assert.equal(fetchFn.calls.filter((call) => call.url === "/api/config/hosts/").length, 1);
  });

  it("warns about invalid documents", async () => {
    const root = page("labnode-sensors");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    const banner = root.querySelector(".alert--warning");
    assert.match(banner.textContent, /^1 document of LabNode sensors in the database does not match the current schema \(LabNode lab 102: config\.0\.interval: Input should be greater than or equal to 0\)\. It is listed, but the daemon skips it until fixed\.$/);
    const invalid = rows(root).find((row) => row.classList.contains("config-row--invalid"));
    assert.match(invalid.querySelector(".warning-icon").title, /^Does not match the schema: config\.0\.interval/);
  });

  it("summarises several invalid documents", async () => {
    const root = page("labnode-sensors");
    const fixture = data().documents["labnode-sensors"];
    fixture.documents[0]._invalid = [];
    fixture.documents[0].label = null;
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/labnode-sensors/": fixture })), document });
    assert.match(root.querySelector(".alert--warning").textContent, /^2 documents .* do not match the current schema \(5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55: does not match the schema; LabNode lab 102: .*They are listed, but the daemon skips them until fixed\.$/);
  });

  it("shows references by label and Tinkerforge UIDs in base58", async () => {
    let root = page("generic-sensors");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(rows(root)[0].cells[2].textContent, "DMM lab 101");
    root = page("generic-sensors");
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "Down" }, 503) })), document });
    assert.equal(rows(root)[0].cells[2].textContent, "6b1f2f0e");
    assert.deepEqual(counts(), ["1", "1", "2"]);
    root = page("tinkerforge-sensors");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(rows(root)[0].cells[1].textContent, "125633 (Dm6)");
    assert.equal(rows(root)[0].cells[2].textContent, "2");
  });

  it("offers no edit affordances to non-staff users", async () => {
    const root = page("hosts", "false");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(rows(root)[0].querySelector(".table__actions a").textContent, "View");
  });

  it("shows an empty collection and documents without label", async () => {
    let root = page("hosts");
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": { documents: [] } })), document });
    assert.equal(root.querySelector(".config-empty").textContent, "No sensor hosts yet.");
    assert.equal(root.querySelector(".config-empty").getAttribute("colspan"), "9");
    root = page("hosts");
    const hosts = documentsOf("hosts").map((host, index) => ({ ...host, label: index > 1 ? host.label : null, description: "" }));
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": { documents: hosts } })), document });
    assert.equal(rows(root)[0].querySelector(".table__title").textContent, "(no label)");
    assert.equal(rows(root)[0].querySelector(".table__sub"), null);
  });

  it("shows a dash for the sensors if the topology graph fails, and only fetches it for hosts", async () => {
    let root = page("hosts");
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/topology/graph/": () => jsonResponse({ error: "Down" }, 503) })), document });
    assert.deepEqual(rows(root).map((row) => row.cells[5].textContent), ["–", "–", "–", "–"]);
    assert.equal(rows(root).length, 4);
    root = page("hosts");
    delete root.dataset.graphUrl;
    let fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.equal(rows(root)[0].cells[5].textContent, "–");
    assert.equal(fetchFn.calls.some((call) => call.url.startsWith("/api/topology/")), false);
    root = page("generic-sensors");
    fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.equal(fetchFn.calls.some((call) => call.url.startsWith("/api/topology/")), false);
    assert.ok(![...root.querySelectorAll("th")].some((th) => th.textContent === "Sensors"));
  });

  it("counts the sensors of the hosts from the graph", () => {
    assert.equal(hostSensors(null), null);
    const graph = {
      nodes: [
        { id: "host:a", kind: "host", data: { driver: "generic" }, ref: { collection: "hosts", id: "a" } },
        { id: "host:b", kind: "host", data: { driver: "custom_tf" }, ref: { collection: "hosts", id: "b" } },
        { id: "host:c", kind: "host", data: { driver: "labnode" }, ref: { collection: "hosts", id: "c" } },
        { id: "host:x", kind: "host", data: { driver: "generic" }, ref: null },
        { id: "orphans", kind: "orphans", data: {}, ref: null },
      ],
      edges: [
        { source: "host:a", target: "sensor:1", kind: "connects" },
        { source: "host:a", target: "sensor:2", kind: "connects" },
        { source: "orphans", target: "sensor:3", kind: "connects" },
        { source: "host:b", target: "discovery:tinkerforge", kind: "may_discover" },
        { source: "kraken:any", target: "host:a", kind: "serves" },
        { source: "host:a", target: "x", kind: "other" },
      ],
    };
    const sensors = hostSensors(graph);
    assert.deepEqual([...sensors], [["a", { count: 2, runtime: false }], ["b", { count: 0, runtime: true }], ["c", { count: 0, runtime: true }]]);
    assert.equal(sensorsCell({ id: "a" }, sensors), "2");
    assert.equal(sensorsCell({ id: "b" }, sensors).textContent, "by UID");
    assert.equal(sensorsCell({ id: "zzz" }, sensors), "–");
    assert.equal(sensorsCell({ id: "a" }, null), "–");
    assert.deepEqual(withSensorsColumn([{ key: "x" }]).map((column) => column.key), ["x", "sensors"]);
    assert.deepEqual(withSensorsColumn([{ key: "x" }, { key: "enabled" }]).map((column) => column.key), ["x", "sensors", "enabled"]);
  });

  it("shows an error if the database is unavailable", async () => {
    const root = page("hosts");
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "The configuration database is unavailable." }, 503) })), document });
    assert.equal(root.querySelector(".alert--error").textContent, "The configuration database is unavailable.");
  });

  it("shows other errors", async () => {
    const root = page("nope");
    assert.equal(await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/nope/": { documents: [] } })), document }), null);
    assert.equal(root.querySelector(".alert--error").textContent, "Could not load the configuration: Unknown collection nope");
  });

  it("redirects to the login page on 401", async () => {
    const root = page("hosts");
    let target = null;
    const location = { pathname: "/config/hosts/", search: "", assign: (url) => (target = url) };
    await mount(root, { fetchFn: async () => jsonResponse({ error: "Authentication required." }, 401), location, document });
    assert.equal(target, "/accounts/login/?next=%2Fconfig%2Fhosts%2F");
  });

  it("describes the first problem of an invalid document", () => {
    assert.equal(firstProblem({ _invalid: [{ loc: ["a", 0], msg: "Bad" }] }), "a.0: Bad");
    assert.equal(firstProblem({ _invalid: [{ msg: "Bad" }] }), "document: Bad");
    assert.equal(firstProblem({ _invalid: [] }), "does not match the schema");
  });

  it("renders a table without references and replaces tab counts", () => {
    const table = renderTable(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors"), { canEdit: true, configUrl: "/config/", topologyUrl: "/", references: {} });
    assert.equal(table.querySelectorAll("tbody tr").length, 1);
    page("hosts");
    setTabCounts(document, { hosts: 1 });
    setTabCounts(document, { hosts: 2 });
    assert.deepEqual(counts(), ["2"]);
  });

  it("mounts automatically", async () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    assert.equal(autoMount(null), null);
    const root = page("hosts");
    const original = globalThis.fetch;
    globalThis.fetch = fakeFetch(routes());
    try {
      const collection = await autoMount(document);
      assert.equal(collection.slug, "hosts");
      assert.equal(rows(root).length, 4);
    } finally {
      globalThis.fetch = original;
    }
  });
});
