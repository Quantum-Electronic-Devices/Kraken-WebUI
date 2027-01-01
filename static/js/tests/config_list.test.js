import assert from "node:assert/strict";
import { setKnownNodes } from "../config/nodes.js";
import { afterEach, describe, it } from "node:test";

import {
  DEFAULT_SORT,
  autoMount,
  firstProblem,
  linkRows,
  listQuery,
  matchesSearch,
  mount,
  parseSearch,
  parseSort,
  renderTable,
  setTabCounts,
  sortDocuments,
  sortQuery,
} from "../pages/config_list.js";
import { NODE_ID, collectionOf, data, documentsOf, schema } from "./config_fixtures.js";
import { h } from "../lib/dom.js";
import { FakeLiveSocket, fakeFetch, jsonResponse } from "./helpers.js";
import { hostSensors, sensorsCell, withSensorsColumn } from "../config/sensors.js";
import { closedNote, newConfigUrl, unconfiguredDevices, unconfiguredNote } from "../config/unconfigured.js";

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
    assert.deepEqual(
      [...root.querySelectorAll("th")].map((th) => th.textContent),
      [
        "Label",
        "Driver",
        "Address",
        "Kraken node",
        "Reconnect interval",
        "Enumeration interval",
        "Sensors",
        "Enabled",
        "Modified",
        "Actions",
      ],
    );
    const labels = rows(root).map((row) => row.querySelector(".table__title").textContent);
    assert.deepEqual(labels, ["DMM lab 101", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"]);
    const [dmm, bus, gpib] = rows(root);
    assert.equal(
      dmm.querySelector(".table__title").getAttribute("href"),
      `/config/hosts/${documentsOf("hosts")[0].id}/`,
    );
    assert.equal(dmm.querySelector(".table__sub").textContent, documentsOf("hosts")[0].description);
    assert.equal(gpib.cells[2].textContent, "192.168.1.40:1234 · pad 22");
    assert.equal(dmm.cells[3].querySelector("[title]").title, NODE_ID);
    // The disabled, unassigned host
    assert.equal(bus.className, "config-row is-disabled");
    assert.equal(bus.querySelector(".tag").className, "tag tag--disabled");
    assert.equal(bus.cells[3].textContent, "Any node");
    assert.match(bus.cells[3].querySelector(".warning-icon").title, /^Unassigned/);
    assert.equal(bus.cells[7].textContent, "No");
    // Sensors: a generic host counts its sensors, Tinkerforge and LabNode hosts match them by UID
    const tinkerforge = rows(root)[3];
    assert.deepEqual(
      rows(root).map((row) => row.cells[6].textContent),
      ["1", "by UID", "0", "by UID"],
    );
    assert.equal(bus.cells[6].querySelector(".muted").title, "Sensors are matched by UID at runtime");
    assert.equal(tinkerforge.cells[6].className, "config-sensors");
    assert.equal(dmm.querySelector(".tag").className, "tag");
    const actions = [...dmm.querySelectorAll(".table__actions a")];
    assert.deepEqual(
      actions.map((a) => a.textContent),
      ["Show in graph"],
    );
    assert.equal(dmm.dataset.href, `/config/hosts/${documentsOf("hosts")[0].id}/`);
    assert.equal(dmm.querySelector(".table__title").getAttribute("href"), dmm.dataset.href);
    assert.equal(actions[0].getAttribute("href"), `/?collection=hosts&id=${documentsOf("hosts")[0].id}`);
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
    assert.match(
      banner.textContent,
      new RegExp(
        "^1 document of LabNode sensors in the database does not match the current schema " +
          "\\(LabNode lab 102: channels\\.0\\.interval: Input should be greater than or equal to 0\\)\\. " +
          "It is listed, but the daemon skips it until fixed\\.$",
      ),
    );
    const invalid = rows(root).find((row) => row.classList.contains("config-row--invalid"));
    assert.match(invalid.querySelector(".warning-icon").title, /^Does not match the schema: channels\.0\.interval/);
  });

  it("summarises several invalid documents", async () => {
    const root = page("labnode-sensors");
    const fixture = data().documents["labnode-sensors"];
    fixture.documents[0]._invalid = [];
    fixture.documents[0].label = null;
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/labnode-sensors/": fixture })), document });
    assert.match(
      root.querySelector(".alert--warning").textContent,
      new RegExp(
        "^2 documents .* do not match the current schema " +
          "\\(5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55: does not match the schema; LabNode lab 102: " +
          ".*They are listed, but the daemon skips them until fixed\\.$",
      ),
    );
  });

  it("shows references by label and Tinkerforge UIDs in base58", async () => {
    let root = page("generic-sensors");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(rows(root)[0].cells[2].textContent, "DMM lab 101");
    root = page("generic-sensors");
    await mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
    });
    assert.equal(rows(root)[0].cells[2].textContent, "6b1f2f0e");
    assert.deepEqual(counts(), ["1", "1", "2"]);
    root = page("tinkerforge-sensors");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.equal(rows(root)[0].cells[1].textContent, "125633 (Dm6)");
    assert.equal(rows(root)[0].cells[2].textContent, "2");
  });

  it("links the rows for non-staff users too (the page shows the document read-only)", async () => {
    const root = page("hosts", "false");
    await mount(root, { fetchFn: fakeFetch(routes()), document });
    assert.deepEqual(
      [...rows(root)[0].querySelectorAll(".table__actions a")].map((a) => a.textContent),
      ["Show in graph"],
    );
    assert.match(rows(root)[0].dataset.href, /^\/config\/hosts\/.+\/$/);
  });

  it("sorts by a column on a click of its header, and keeps the order in the URL", async () => {
    const root = page("hosts");
    const urls = [];
    const win = {
      history: { replaceState: (state, title, url) => urls.push(url) },
      location: globalThis.location,
      addEventListener: () => {},
    };
    await mount(root, {
      fetchFn: fakeFetch(routes()),
      document,
      window: win,
      location: { pathname: "/config/hosts/", search: "" },
    });
    const labels = () => rows(root).map((row) => row.querySelector(".table__title").textContent);
    const header = (title) => [...root.querySelectorAll("th")].find((th) => th.textContent === title);
    const sorted = () =>
      [...root.querySelectorAll("th[aria-sort]")].map((th) => [th.textContent, th.getAttribute("aria-sort")]);
    // By label by default
    assert.deepEqual(sorted(), [["Label", "ascending"]]);
    assert.ok(header("Label").querySelector(".icon--chevron-up"));
    assert.deepEqual(labels(), ["DMM lab 101", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"]);
    // Addresses by the numbers in them: 10.0.0.5 before 192.168.1.40
    header("Address").querySelector("button").click();
    assert.deepEqual(labels(), ["LabNode bus", "Prologix GPIB", "DMM lab 101", "Tinkerforge lab 101"]);
    assert.deepEqual(sorted(), [["Address", "ascending"]]);
    assert.equal(document.activeElement, header("Address").querySelector("button"), "the focus stays on the header");
    header("Address").querySelector("button").click();
    assert.deepEqual(labels(), ["Tinkerforge lab 101", "DMM lab 101", "Prologix GPIB", "LabNode bus"]);
    assert.deepEqual(sorted(), [["Address", "descending"]]);
    assert.ok(header("Address").querySelector(".icon--chevron-down"));
    // Equal values keep the order of the labels, in both directions
    header("Reconnect interval").querySelector("button").click();
    assert.deepEqual(labels(), ["LabNode bus", "Prologix GPIB", "Tinkerforge lab 101", "DMM lab 101"]);
    header("Label").querySelector("button").click();
    header("Label").querySelector("button").click();
    assert.deepEqual(labels(), ["Tinkerforge lab 101", "Prologix GPIB", "LabNode bus", "DMM lab 101"]);
    assert.deepEqual(urls, [
      "/config/hosts/?sort=address",
      "/config/hosts/?sort=-address",
      "/config/hosts/?sort=reconnect_interval",
      "/config/hosts/",
      "/config/hosts/?sort=-label",
    ]);
  });

  it("starts with the order in the URL", async () => {
    const root = page("hosts");
    await mount(root, {
      fetchFn: fakeFetch(routes()),
      document,
      location: { pathname: "/config/hosts/", search: "?sort=-reconnect_interval" },
    });
    assert.deepEqual(
      rows(root).map((row) => row.querySelector(".table__title").textContent),
      ["DMM lab 101", "LabNode bus", "Prologix GPIB", "Tinkerforge lab 101"],
    );
    assert.equal(root.querySelector("th[aria-sort]").textContent, "Reconnect interval");
    // Clicking without a browser window (history) still sorts
    root.querySelector("th[aria-sort] button").click();
    assert.equal(root.querySelector("th[aria-sort]").getAttribute("aria-sort"), "ascending");
  });

  it("lists only the documents matching the search, and keeps the search in the URL", async () => {
    const root = page("hosts");
    const search = document.createElement("input");
    search.id = "config-search";
    document.body.prepend(search);
    const urls = [];
    const win = {
      history: { replaceState: (state, title, url) => urls.push(url) },
      location: globalThis.location,
      addEventListener: () => {},
    };
    await mount(root, {
      fetchFn: fakeFetch(routes()),
      document,
      window: win,
      location: { pathname: "/config/hosts/", search: "?q=lab" },
    });
    const labels = () => rows(root).map((row) => row.querySelector(".table__title")?.textContent ?? row.textContent);
    // Started with the search of the URL
    assert.equal(search.value, "lab");
    // Ctrl+F goes to the search field first
    document.body.dispatchEvent(
      new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true }),
    );
    assert.equal(document.activeElement, search);
    assert.deepEqual(labels(), ["DMM lab 101", "LabNode bus", "Tinkerforge lab 101"]);
    // Any column: the address, case insensitive
    search.value = "  192.168.1.6 ";
    search.dispatchEvent(new Event("input"));
    assert.deepEqual(labels(), ["Tinkerforge lab 101"]);
    assert.equal(counts()[0], "4", "the tab counts all documents");
    // Sorting (a redraw) keeps the search
    root.querySelector("th button").click();
    assert.deepEqual(labels(), ["Tinkerforge lab 101"]);
    search.value = "nothing like this";
    search.dispatchEvent(new Event("input"));
    assert.deepEqual(labels(), ["Nothing matches “nothing like this”."]);
    search.value = "";
    search.dispatchEvent(new Event("input"));
    assert.equal(rows(root).length, 4);
    assert.deepEqual(urls, [
      "/config/hosts/?q=%20%20192.168.1.6%20",
      "/config/hosts/?sort=-label&q=%20%20192.168.1.6%20",
      "/config/hosts/?sort=-label&q=nothing%20like%20this",
      "/config/hosts/?sort=-label",
    ]);
  });

  it("matches the search against the label, the description and the cells", () => {
    const columns = [
      { key: "v", cell: (doc) => doc.v },
      { key: "n", cell: (doc) => h("span", {}, doc.n) },
    ];
    const doc = { label: null, description: "Next to the Window", v: 42, n: "Bench" };
    assert.equal(matchesSearch(doc, columns, "", {}), true);
    assert.equal(matchesSearch(doc, columns, "window", {}), true);
    assert.equal(matchesSearch(doc, columns, "42", {}), true);
    assert.equal(matchesSearch(doc, columns, "BENCH", {}), true);
    assert.equal(matchesSearch(doc, columns, "lab", {}), false);
    // The UUIDs of the document, its Kraken node and its host
    const uuids = { id: "0d2f6f7e-8a5b", node_id: "a4777632-3de5", host: "6b1f2f0e-3c39" };
    for (const query of ["0D2F6F7E", "3de5", "6b1f2f0e-3c39"]) {
      assert.equal(matchesSearch({ ...doc, ...uuids }, columns, query, {}), true);
      assert.equal(matchesSearch(doc, columns, query, {}), false);
    }
    assert.equal(matchesSearch({ ...doc, ...uuids }, columns, "0d", {}), false);
    assert.equal(parseSearch(""), "");
    assert.equal(parseSearch("?sort=-port&q=a%20b"), "a b");
    assert.equal(listQuery(DEFAULT_SORT), "");
    assert.equal(listQuery(DEFAULT_SORT, "a&b"), "?q=a%26b");
  });

  it("parses and writes the order, and puts empty cells last", () => {
    assert.deepEqual(parseSort(""), DEFAULT_SORT);
    assert.deepEqual(parseSort("?sort=-"), DEFAULT_SORT);
    assert.deepEqual(parseSort("?sort=port"), { key: "port", descending: false });
    assert.deepEqual(parseSort("?sort=-port"), { key: "port", descending: true });
    assert.equal(sortQuery(DEFAULT_SORT), "");
    assert.equal(sortQuery({ key: "label", descending: true }), "?sort=-label");
    assert.equal(sortQuery({ key: "a b", descending: false }), "?sort=a%20b");
    const docs = [
      { label: "b", v: "–" },
      { label: "a", v: null },
      { label: "c", v: "9" },
      { label: "d", v: "10" },
      { label: null, v: "1" },
    ];
    const columns = [
      { key: "v", cell: (doc) => doc.v },
      { key: "n", cell: (doc) => h("span", {}, doc.v ?? "") },
    ];
    const order = (sort) => sortDocuments(docs, columns, sort, {}).map((doc) => doc.label);
    assert.deepEqual(order({ key: "v", descending: false }), [null, "c", "d", "a", "b"]);
    assert.deepEqual(order({ key: "v", descending: true }), ["d", "c", null, "a", "b"]);
    assert.deepEqual(order({ key: "n", descending: false }), [null, "c", "d", "a", "b"], "the text of nodes");
    // An unknown column sorts by label; documents without label come last
    assert.deepEqual(order({ key: "gone", descending: false }), ["a", "b", "c", "d", null]);
    // A column with a sort value (e.g. the full time of "Modified") is sorted by it, not by its text
    const byValue = [{ key: "s", sortValue: (doc) => doc.v, cell: () => "same" }];
    assert.deepEqual(
      sortDocuments(docs, byValue, { key: "s", descending: true }, {}).map((doc) => doc.label),
      ["d", "c", null, "a", "b"],
    );
    // Ties between documents without label
    const unlabeled = [
      { label: null, v: "1" },
      { label: null, v: "1" },
    ];
    assert.equal(sortDocuments(unlabeled, columns, { key: "v", descending: false }, {}).length, 2);
    // Cells that only differ in case are ties, in natural order of the labels, ties by the label
    const cased = [
      { label: "pid 10", v: "On" },
      { label: "PID 2", v: "on" },
      { label: "pid 2", v: "ON" },
      { label: "pid 1", v: "off" },
    ];
    const casedOrder = (descending) => sortDocuments(cased, columns, { key: "v", descending }, {}).map((d) => d.label);
    assert.deepEqual(casedOrder(false), ["pid 1", "PID 2", "pid 2", "pid 10"]);
    assert.deepEqual(casedOrder(true), ["PID 2", "pid 2", "pid 10", "pid 1"]);
  });

  it("shows an empty collection and documents without label", async () => {
    let root = page("hosts");
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": { documents: [] } })), document });
    assert.equal(root.querySelector(".config-empty").textContent, "No sensor hosts yet.");
    assert.equal(root.querySelector(".config-empty").getAttribute("colspan"), "10");
    // Brand names keep their case
    root = page("labnode-sensors");
    await mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/labnode-sensors/": { documents: [] } })),
      document,
    });
    assert.equal(root.querySelector(".config-empty").textContent, "No LabNode sensors yet.");
    root = page("hosts");
    const hosts = documentsOf("hosts").map((host, index) => ({
      ...host,
      label: index > 1 ? host.label : null,
      description: "",
    }));
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/hosts/": { documents: hosts } })), document });
    // Documents without label come last
    assert.equal(rows(root).at(-1).querySelector(".table__title").textContent, "(no label)");
    assert.equal(rows(root).at(-1).querySelector(".table__sub"), null);
  });

  it("names the Kraken nodes of the hosts, and only loads them for hosts", async () => {
    let root = page("hosts");
    root.dataset.devicesUrl = "/api/live/devices/";
    const nodes = [
      {
        node_id: NODE_ID,
        online: true,
        label: "Lab 1",
        hostname: "lab1-pi",
        address: "192.168.1.23",
        version: "5.1.0",
      },
    ];
    let fetchFn = fakeFetch(routes({ "/api/live/devices/": { nodes, devices: [] } }));
    await mount(root, { fetchFn, document });
    const cell = root.querySelector(".config-node-id");
    assert.equal(cell.textContent, "Lab 1");
    assert.match(cell.title, /lab1-pi \(192\.168\.1\.23\)/);
    setKnownNodes([]);
    root = page("generic-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.equal(
      fetchFn.calls.some((call) => call.url.startsWith("/api/live/")),
      false,
    );
  });

  it("updates the Kraken nodes of the hosts live, and only watches them for hosts", async () => {
    const socket = new FakeLiveSocket();
    const root = page("hosts");
    await mount(root, { fetchFn: fakeFetch(routes()), document, socket });
    assert.deepEqual(socket.streams, ["devices"]);
    const cell = () => root.querySelector(".config-node-id");
    assert.equal(cell().textContent, NODE_ID.slice(0, 8));
    await socket.update("devices", {
      nodes: [{ node_id: NODE_ID, online: true, label: "Lab 1", hostname: "lab1-pi", address: "192.168.1.23" }],
      hosts: [],
      devices: [],
    });
    assert.equal(cell().textContent, "Lab 1");
    // The same nodes again keep the table, so the row under the mouse keeps its hover outline
    const table = root.querySelector("table");
    await socket.update("devices", {
      nodes: [{ node_id: NODE_ID, online: true, label: "Lab 1", hostname: "lab1-pi", address: "192.168.1.23" }],
      hosts: [],
      devices: [],
    });
    assert.equal(root.querySelector("table"), table);
    await socket.update("devices", {
      nodes: [
        { node_id: NODE_ID, online: false, label: "Lab 1 (spare)", hostname: "lab1-pi", address: "192.168.1.23" },
      ],
      hosts: [],
      devices: [],
    });
    assert.equal(cell().textContent, "Lab 1 (spare)");
    assert.match(cell().title, /Offline/);
    setKnownNodes([]);
    const sensors = new FakeLiveSocket();
    await mount(page("generic-sensors"), { fetchFn: fakeFetch(routes()), document, socket: sensors });
    assert.deepEqual(sensors.streams, []);
  });

  it("lists the devices found without a config above the table and follows the pushed devices", async () => {
    const found = {
      nodes: [],
      hosts: [
        { host_uuid: "H-TF", label: "Tinkerforge lab", driver: "tinkerforge2" },
        { host_uuid: "h-ln", label: "Labnode bus", driver: "labnode" },
      ],
      devices: [
        {
          host_uuid: "h-tf",
          device_uuid: "d-temp",
          driver: "Temperature Bricklet 2.0",
          uid: 125634,
          configured: false,
        },
        { host_uuid: "h-ln", device_uuid: "d-pid", driver: "PID Controller", uid: 1042, configured: false },
      ],
    };
    const socket = new FakeLiveSocket();
    const root = page("tinkerforge-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/live/devices/": found })), document, socket });
    assert.deepEqual(socket.streams, ["devices"]);
    const note = () => root.querySelector(".config-unconfigured");
    assert.equal(root.firstElementChild, note());
    assert.match(note().textContent, /^1 Tinkerforge device was found without a config\. It sends no data/);
    assert.equal(note().querySelector("a").getAttribute("href"), "/config/tinkerforge-sensors/new/?uid=125634");
    // The list is collapsed until the user opens it, and stays open when the devices are pushed again
    const details = () => note().querySelector("details");
    assert.equal(details().open, false);
    details().open = true;
    details().dispatchEvent(new Event("toggle"));
    await socket.update("devices", { ...found });
    assert.equal(details().open, true);
    details().open = false;
    details().dispatchEvent(new Event("toggle"));
    await socket.update("devices", { ...found });
    assert.equal(details().open, false);
    // The device got a config
    await socket.update("devices", { ...found, devices: found.devices.slice(1) });
    assert.equal(note(), null);

    const labnode = page("labnode-sensors", "false");
    labnode.dataset.devicesUrl = "/api/live/devices/";
    await mount(labnode, { fetchFn: fakeFetch(routes({ "/api/live/devices/": found })), document, socket: null });
    assert.match(labnode.querySelector(".config-unconfigured").textContent, /PID Controller1UID 1042Labnode bus$/);
    assert.equal(labnode.querySelector(".config-unconfigured a"), null); // viewers cannot create configs
  });

  it("groups the devices without a config by name and keeps the groups open that the user opened", async () => {
    const device = (host, uid, driver) => ({
      host_uuid: host,
      device_uuid: `d-${uid}`,
      driver,
      uid,
      configured: false,
    });
    const found = {
      hosts: [
        { host_uuid: "h-1", label: "room 10", driver: "labnode" },
        { host_uuid: "h-2", label: "room 2", driver: "labnode" },
      ],
      devices: [
        device("h-1", 1, "PID"),
        device("h-2", 3, "PID"),
        device("h-2", 2, "PID"),
        device("h-1", 4, "Humidity"),
      ],
    };
    const socket = new FakeLiveSocket();
    const root = page("labnode-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    await mount(root, { fetchFn: fakeFetch(routes({ "/api/live/devices/": found })), document, socket });
    const groups = () => [...root.querySelectorAll(".config-unconfigured__group")];
    const shown = () =>
      groups().map((group) => [
        group.querySelector("summary").textContent,
        group.open,
        [...group.querySelectorAll(".mono")].map((uid) => uid.textContent),
      ]);
    assert.deepEqual(shown(), [
      ["Humidity1", false, ["UID 4"]],
      ["PID3", false, ["UID 2", "UID 3", "UID 1"]], // by the label of the host, then by UID
    ]);
    const toggle = (index, open) => {
      groups()[index].open = open;
      groups()[index].dispatchEvent(new Event("toggle"));
    };
    toggle(0, true);
    toggle(1, true);
    toggle(0, false);
    await socket.update("devices", { ...found, devices: [...found.devices, device("h-2", 5, "Air")] });
    assert.deepEqual(
      shown().map(([name, open]) => [name, open]),
      [
        ["Air1", false],
        ["Humidity1", false],
        ["PID3", true],
      ],
    );
  });

  it("shows no devices without a config if they cannot be loaded", async () => {
    const root = page("tinkerforge-sensors");
    root.dataset.devicesUrl = "/api/live/devices/";
    const fetchFn = fakeFetch(routes({ "/api/live/devices/": () => jsonResponse({ error: "Down" }, 503) }));
    await mount(root, { fetchFn, document, socket: null });
    assert.equal(root.querySelector(".config-unconfigured"), null);
    assert.ok(rows(root).length);
  });

  it("builds the links and the list of the devices without a config", () => {
    assert.equal(newConfigUrl("/config/", "tinkerforge", 5, "d"), "/config/tinkerforge-sensors/new/?uid=5");
    assert.equal(newConfigUrl("/config/", "labnode", null, "d"), "/config/labnode-sensors/new/?id=d");
    assert.equal(newConfigUrl("/config/", "labnode", undefined, "d"), "/config/labnode-sensors/new/?id=d");
    const device = (host, uid, driver = "Bricklet") => ({
      host_uuid: host,
      device_uuid: `d-${uid}`,
      driver,
      uid,
      configured: false,
    });
    const list = {
      hosts: [
        // The daemon names its Tinkerforge driver "tinkerforge2", the plain name is accepted too
        { host_uuid: "b", label: "B", driver: "tinkerforge2" },
        { host_uuid: "a", label: null, driver: "tinkerforge" },
        { host_uuid: "g", label: "GPIB", driver: "generic_ethernet2" },
      ],
      devices: [device("b", 2), device("b", 1), device("a", null), device("a", 3), device("z", 4), device("g", 5)],
    };
    const found = unconfiguredDevices(list, "tinkerforge");
    assert.deepEqual(
      found.map(({ device: item }) => item.uid),
      [null, 3, 1, 2],
    );
    // The hosts in natural order: numbers by their value, case insensitive, ties by the label
    const labs = {
      hosts: ["Lab 10", "lab 2", "Lab 2"].map((label, index) => ({
        host_uuid: `l${index}`,
        label,
        driver: "tinkerforge",
      })),
      devices: [device("l0", 1), device("l1", 2), device("l2", 3)],
    };
    assert.deepEqual(
      unconfiguredDevices(labs, "tinkerforge").map(({ host }) => host.label),
      ["Lab 2", "lab 2", "Lab 10"],
    );
    assert.deepEqual(unconfiguredDevices({}, "tinkerforge"), []);
    assert.equal(unconfiguredNote([], "tinkerforge", { configUrl: "/config/", canEdit: true }), null);
    const note = unconfiguredNote(
      [{ device: device("a", null, ""), host: { host_uuid: "a", label: "" } }, ...found.slice(2)],
      "tinkerforge",
      { configUrl: "/config/", canEdit: true },
    );
    assert.match(note.textContent, /^3 Tinkerforge devices were found without a config\. They send no data/);
    const unknown = note.querySelector("details details:last-child");
    assert.equal(unknown.textContent, "Unknown device1UID –aCreate config");
    // Collapsed by default, open if asked
    assert.equal(note.querySelector("details").open, false);
    const state = { ...closedNote(), open: true };
    const open = unconfiguredNote(found, "tinkerforge", { configUrl: "/config/", canEdit: true, state });
    assert.equal(open.querySelector("details").open, true);
  });

  it("shows a dash for the sensors if the topology graph fails, and only fetches it for hosts", async () => {
    let root = page("hosts");
    await mount(root, {
      fetchFn: fakeFetch(routes({ "/api/topology/graph/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
    });
    assert.deepEqual(
      rows(root).map((row) => row.cells[5].textContent),
      ["–", "–", "–", "–"],
    );
    assert.equal(rows(root).length, 4);
    root = page("hosts");
    delete root.dataset.graphUrl;
    let fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.equal(rows(root)[0].cells[5].textContent, "–");
    assert.equal(
      fetchFn.calls.some((call) => call.url.startsWith("/api/topology/")),
      false,
    );
    root = page("generic-sensors");
    fetchFn = fakeFetch(routes());
    await mount(root, { fetchFn, document });
    assert.equal(
      fetchFn.calls.some((call) => call.url.startsWith("/api/topology/")),
      false,
    );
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
    assert.deepEqual(
      [...sensors],
      [
        ["a", { count: 2, runtime: false }],
        ["b", { count: 0, runtime: true }],
        ["c", { count: 0, runtime: true }],
      ],
    );
    assert.equal(sensorsCell({ id: "a" }, sensors), "2");
    assert.equal(sensorsCell({ id: "b" }, sensors).textContent, "by UID");
    assert.equal(sensorsCell({ id: "zzz" }, sensors), "–");
    assert.equal(sensorsCell({ id: "a" }, null), "–");
    assert.deepEqual(
      withSensorsColumn([{ key: "x" }]).map((column) => column.key),
      ["x", "sensors"],
    );
    assert.deepEqual(
      withSensorsColumn([{ key: "x" }, { key: "enabled" }]).map((column) => column.key),
      ["x", "sensors", "enabled"],
    );
  });

  it("retries while the database or the server is unavailable", async () => {
    const root = page("hosts");
    let failure = () => jsonResponse({ error: "The configuration database is unavailable." }, 503);
    const timers = [];
    const setTimeoutFn = (callback, delay) => timers.push({ callback, delay });
    const flush = () => new Promise((resolve) => setImmediate(resolve));
    const mounted = mount(root, {
      fetchFn: fakeFetch(
        routes({ "/api/config/hosts/": () => (failure ? failure() : jsonResponse(data().documents.hosts)) }),
      ),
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
    assert.equal((await mounted).slug, "hosts");
    assert.equal(rows(root).length, 4);
  });

  it("stops retrying when the page is gone or the session expired", async () => {
    let root = page("hosts");
    const timers = [];
    const setTimeoutFn = (callback) => timers.push(callback);
    const flush = () => new Promise((resolve) => setImmediate(resolve));
    let mounted = mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "Down" }, 503) })),
      document,
      setTimeoutFn,
    });
    await flush();
    root.remove();
    timers.pop()(); // the page is gone
    assert.equal(await mounted, null);

    root = page("hosts");
    let status = 503;
    let target = null;
    const location = { pathname: "/config/hosts/", search: "", assign: (url) => (target = url) };
    mounted = mount(root, {
      fetchFn: fakeFetch(routes({ "/api/config/hosts/": () => jsonResponse({ error: "Down" }, status) })),
      document,
      setTimeoutFn,
      location,
    });
    await flush();
    status = 401;
    timers.pop()();
    assert.equal(await mounted, null);
    assert.equal(target, null); // the header asks to log in again
    assert.equal(timers.length, 0);
  });

  it("shows other errors", async () => {
    const root = page("nope");
    assert.equal(
      await mount(root, { fetchFn: fakeFetch(routes({ "/api/config/nope/": { documents: [] } })), document }),
      null,
    );
    assert.equal(
      root.querySelector(".alert--error").textContent,
      "Could not load the configuration: Unknown collection nope",
    );
  });

  it("redirects to the login page on 401", async () => {
    const root = page("hosts");
    let target = null;
    const location = { pathname: "/config/hosts/", search: "", assign: (url) => (target = url) };
    await mount(root, {
      fetchFn: async () => jsonResponse({ error: "Authentication required." }, 401),
      location,
      document,
    });
    assert.equal(target, "/accounts/login/?next=%2Fconfig%2Fhosts%2F");
  });

  it("describes the first problem of an invalid document", () => {
    assert.equal(firstProblem({ _invalid: [{ loc: ["a", 0], msg: "Bad" }] }), "a.0: Bad");
    assert.equal(firstProblem({ _invalid: [{ msg: "Bad" }] }), "document: Bad");
    assert.equal(firstProblem({ _invalid: [] }), "does not match the schema");
  });

  it("renders a table without references and replaces tab counts", () => {
    const table = renderTable(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors"), {
      canEdit: true,
      configUrl: "/config/",
      topologyUrl: "/",
      references: {},
    });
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

describe("clickable rows", () => {
  /** A tbody with a linked row (label link, plain cell, "Show in graph" link) and a row without link. */
  function table(selection = "") {
    const calls = [];
    const tbody = document.createElement("tbody");
    tbody.innerHTML =
      '<tr data-href="/config/hosts/1/"><td><a href="/config/hosts/1/">Label</a></td><td><span>cell</span></td>' +
      '<td><a href="/?id=1">Show in graph</a></td></tr><tr><td>empty</td></tr>';
    document.body.append(tbody);
    linkRows(tbody, {
      location: { assign: (url) => calls.push(["navigate", url]) },
      open: (...args) => calls.push(["tab", ...args]),
      getSelection: () => selection,
    });
    return { tbody, calls, cell: tbody.querySelector("span"), plain: tbody.rows[1].cells[0] };
  }
  const click = (el, init = {}) =>
    el.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true, ...init }));
  const aux = (el, button) => el.dispatchEvent(new window.MouseEvent("auxclick", { bubbles: true, button }));
  const TAB = ["tab", "/config/hosts/1/", "_blank", "noopener"];

  afterEach(() => document.body.replaceChildren());

  it("opens the document on a click anywhere in the row", () => {
    const { calls, cell } = table();
    click(cell);
    assert.deepEqual(calls, [["navigate", "/config/hosts/1/"]]);
  });

  it("opens a new tab with Ctrl/Cmd or the middle button", () => {
    const { calls, cell } = table();
    click(cell, { ctrlKey: true });
    click(cell, { metaKey: true });
    aux(cell, 1);
    aux(cell, 2); // the right button opens the context menu
    assert.deepEqual(calls, [TAB, TAB, TAB]);
  });

  it("leaves links, selected text and rows without link alone", () => {
    const { tbody, calls, plain } = table();
    for (const link of tbody.querySelectorAll("a")) {
      link.addEventListener("click", (event) => event.preventDefault()); // jsdom does not navigate
      click(link);
      aux(link, 1);
    }
    click(plain);
    assert.deepEqual(calls, []);
    const selected = table("Label");
    click(selected.cell);
    assert.deepEqual(selected.calls, []);
  });

  it("works without a selection API and uses the browser window by default", () => {
    const calls = [];
    const tbody = document.createElement("tbody");
    tbody.innerHTML = '<tr data-href="/x/"><td>cell</td></tr>';
    linkRows(tbody, { location: { assign: (url) => calls.push(url) } });
    click(tbody.rows[0].cells[0]);
    assert.deepEqual(calls, ["/x/"]);
    assert.equal(linkRows(document.createElement("tbody")).tagName, "TBODY");
  });
});
