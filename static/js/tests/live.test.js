import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";

import { CONNECTION_EVENT } from "../lib/connection.js";
import { readFilters } from "../lib/filter_menu.js";
import { toCSV } from "../live/csv.js";
import { FakeLiveSocket, fakeFetch, fakeHistory, fakeLocation, jsonResponse, tick } from "./helpers.js";
import { CHART_HEIGHT, NO_DATA_TEXT } from "../live/charts.js";
import { DEFAULT_FILTERS, DEFAULT_WINDOW, readSelectedTopics, readWindow, topicQuery } from "../live/options.js";
import { formatTime } from "../live/stats.js";
import { breakableTopic } from "../live/stats_table.js";
import { MAX_AGE, TICK_INTERVAL, autoMount, loadUPlot, mount } from "../pages/live.js";

const NOW = 1_800_000_000; // seconds

class FakeUPlot {
  static instances = [];

  constructor(opts, data, el) {
    this.opts = opts;
    this.data = data;
    this.el = el;
    this.setDataCalls = 0;
    this.sizes = [];
    this.destroyed = false;
    this.scales = { y0: { min: 0, max: 1 }, y1: { min: 9.999865, max: 9.999871 } };
    FakeUPlot.instances.push(this);
  }

  setData(data) {
    this.data = data;
    this.setDataCalls += 1;
  }

  setSize(size) {
    this.sizes.push(size);
  }

  destroy() {
    this.destroyed = true;
  }
}

/**
 * The text of the tooltip of a chart with the cursor on a point where line `series` (1-based) has `value` and the other
 * lines none: the tooltip plugin of the chart on a minimal double of uPlot.
 */
function tooltipOf(chart, series, value) {
  const over = document.createElement("div");
  const data = chart.opts.series.map((_, i) => [i === 0 ? NOW : i === series ? value : null]);
  const u = {
    over,
    root: over,
    data,
    series: chart.opts.series.map((options) => ({ ...options, show: true })),
    cursor: { idx: 0, idxs: data.map(() => 0), left: 5, top: 5 },
    valToPos: (v) => v,
    setCursor() {},
  };
  const { hooks } = chart.opts.plugins[0];
  hooks.init(u);
  hooks.setCursor(u);
  return {
    time: over.querySelector(".live-tooltip__time").textContent,
    labels: [...over.querySelectorAll(".live-tooltip__label")].map((el) => el.textContent),
    value: over.querySelectorAll(".live-tooltip__value")[series - 1].textContent,
  };
}

const GRAPH = {
  nodes: [
    { id: "sensor:dmm", kind: "sensor", label: "HP 3458A DMM", enabled: true },
    { id: "sensor:hum", kind: "sensor", label: "Humidity bricklet", enabled: true },
    { id: "sensor:pid", kind: "sensor", label: "PID controller 1", enabled: false },
    { id: "channel:lab1/dmm/voltage", kind: "channel", label: "v", enabled: true, data: { topic: "lab1/dmm/voltage" } },
    { id: "channel:lab1/humidity", kind: "channel", label: "h", enabled: true, data: { topic: "lab1/humidity" } },
    { id: "channel:lab1/temperature", kind: "channel", label: "t", enabled: true, data: { topic: "lab1/temperature" } },
    { id: "channel:lab1/pid/output", kind: "channel", label: "o", enabled: false, data: { topic: "lab1/pid/output" } },
    {
      id: "channel:lab1/pid/setpoint",
      kind: "channel",
      label: "s",
      enabled: false,
      data: { topic: "lab1/pid/setpoint" },
    },
  ],
  edges: [
    { source: "sensor:dmm", target: "channel:lab1/dmm/voltage", kind: "publishes" },
    { source: "sensor:hum", target: "channel:lab1/humidity", kind: "publishes" },
    { source: "sensor:hum", target: "channel:lab1/temperature", kind: "publishes" },
    { source: "sensor:pid", target: "channel:lab1/pid/output", kind: "publishes" },
    { source: "sensor:pid", target: "channel:lab1/pid/setpoint", kind: "publishes" },
  ],
};

const channel = (topic, unit, value, timestamp, rate = 1) => ({
  topic,
  unit,
  value,
  timestamp,
  rate,
  uuid: "u",
  sid: 0,
  message_count: 1,
});

const CHANNELS = [
  channel("lab1/temperature", "°C", 22.41, NOW - 1),
  channel("lab1/humidity", "%", 41.2, NOW - 1),
  channel("lab1/dmm/voltage", "V", 9.99987, NOW - 0.5, 2),
  channel("lab1/pid/setpoint", "°C", 22.5, NOW - 30, 0.1),
  { ...channel("lab2/pressure", "hPa", 1013.2, NOW - 2, 0.5), uuid: "5a8c3e1f-7b2d-4c9a-9e0f-3b6d8a2c1e55" },
];

const HISTORY = {
  "lab1/temperature": { unit: "°C", timestamps: [NOW - 100, NOW - 50, NOW - 2], values: [22.3, 22.5, 22.4] },
  "lab1/humidity": { unit: "%", timestamps: [NOW - 90, NOW - 3], values: [41, null] },
  "lab1/dmm/voltage": { unit: "V", timestamps: [NOW - 4000, NOW - 10], values: [9.99986, 9.99988] },
  "lab2/pressure": { unit: "hPa", timestamps: [NOW - 5], values: [1013] },
  // A sensor that publishes two readings with the same timestamp to one topic
  "lab3/wavemeter": {
    unit: "Hz",
    timestamps: [NOW - 20, NOW - 20, NOW - 10, NOW - 10],
    values: [1.5e14, 2.5e14, 1.6e14, 2.6e14],
    sids: [0, 1, 0, 1],
  },
};

function historyRoute(history = HISTORY) {
  return (url) => {
    const params = new URL(url, "http://localhost").searchParams;
    const since = Number(params.get("since") ?? -Infinity);
    const items = params
      .getAll("topic")
      .filter((topic) => history[topic])
      .map((topic) => {
        const { unit, timestamps, values, sids } = history[topic];
        const keep = timestamps.map((t, i) => i).filter((i) => timestamps[i] > since);
        const item = { topic, unit, timestamps: keep.map((i) => timestamps[i]), values: keep.map((i) => values[i]) };
        return sids ? { ...item, sids: keep.map((i) => sids[i]) } : item;
      });
    return jsonResponse(items);
  };
}

function setupDom(preset) {
  document.body.replaceChildren();
  if (preset !== undefined) {
    const script = document.createElement("script");
    script.id = "live-selected-topics";
    script.type = "application/json";
    script.textContent = JSON.stringify(preset);
    document.body.append(script);
  }
  const root = document.createElement("div");
  root.id = "live";
  Object.assign(root.dataset, {
    channelsUrl: "/api/live/channels/",
    historyUrl: "/api/live/history/",
    graphUrl: "/api/topology/graph/",
  });
  document.body.append(root);
  return root;
}

/** The channels of the ?topic= parameters of most tests: the page picks none by itself. */
const PLOTTED = ["lab1/dmm/voltage", "lab1/humidity", "lab1/temperature"];

async function setup({
  preset = PLOTTED,
  routes = {},
  nowMs = NOW * 1000,
  status,
  withSocket = true,
  search = "",
} = {}) {
  const root = setupDom(preset);
  if (status !== undefined) {
    root.dataset.statusUrl = "/api/live/status/";
    routes = { "/api/live/status/": status, ...routes };
  }
  const frames = [];
  const intervals = [];
  const timeouts = [];
  const listeners = {};
  const clock = { ms: nowMs };
  const unauthorized = [];
  const reports = [];
  const socket = withSocket ? new FakeLiveSocket("connecting") : null;
  currentSocket = socket;
  const fetchFn = fakeFetch({
    "/api/live/channels/": CHANNELS,
    "/api/topology/graph/": GRAPH,
    "/api/live/history/": historyRoute(),
    ...routes,
  });
  const location = Object.assign(fakeLocation("/live/"), { search });
  const history = fakeHistory(location);
  const urls = history.urls;
  const win = {
    location,
    history,
    addEventListener: (type, fn) => (listeners[type] = fn),
    removeEventListener: (type, fn) => listeners[type] === fn && delete listeners[type],
  };
  const page = mount(root, {
    fetchFn,
    socket,
    uPlot: FakeUPlot,
    setIntervalFn: (fn, ms) => intervals.push({ fn, ms }),
    clearIntervalFn: (id) => intervals.splice(id - 1, 1, null),
    setTimeoutFn: (fn, ms) => timeouts.push({ fn, ms }),
    requestFrame: (fn) => frames.push(fn),
    now: () => clock.ms,
    doc: document,
    win,
    onUnauthorized: () => unauthorized.push(true),
    report: (state) => reports.push(state),
    capacity: 100,
  });
  await page.ready;
  await settle();
  const flush = () => {
    for (const fn of frames.splice(0)) {
      fn();
    }
  };
  flush();
  return {
    root,
    page,
    frames,
    flush,
    intervals,
    timeouts,
    urls,
    listeners,
    clock,
    fetchFn,
    socket,
    unauthorized,
    reports,
    win,
  };
}

async function settle() {
  for (let i = 0; i < 5; i++) {
    await tick();
  }
}

let currentSocket = null; // the socket of the last setup()

/** The subscriptions of the stream "data" of the last setup(). */
const dataListens = () => currentSocket.listens.filter(([stream]) => stream === "data");

/**
 * The last subscription of the stream "data", driven like an event source: emit("data" | "overflow", data) sends an
 * event, emit("open"), emit("error") and emit("closed") change the state of the socket.
 */
function lastSource() {
  const socket = currentSocket;
  const listener = socket.listeners.get("data");
  const states = { open: "open", error: "lost", closed: "expired" };
  return {
    topics: dataListens().at(-1)?.[1].topics,
    emit(type, data) {
      if (type in states) {
        socket.setState(states[type]);
      } else {
        listener.onEvent(type, data);
      }
    },
    get closed() {
      return socket.listeners.get("data") !== listener;
    },
  };
}
const groupOf = (root, label) =>
  [...root.querySelectorAll(".live-group")].find((el) => el.querySelector(".live-group__label").textContent === label);
const rowOf = (root, topic) =>
  [...root.querySelectorAll(".live-channel")].find((row) => row.textContent.includes(topic));
const statsRows = (root) =>
  [...root.querySelectorAll(".live-stats tbody tr")].map((tr) => [...tr.children].map((cell) => cell.textContent));

beforeEach(() => {
  FakeUPlot.instances = [];
});

afterEach(() => {
  document.body.replaceChildren();
});

describe("live page helpers", () => {
  it("builds topic queries", () => {
    assert.equal(topicQuery([]), "");
    assert.equal(topicQuery(["a/b", "c"]), "topic=a%2Fb&topic=c");
    assert.equal(topicQuery(["a"], 12.5), "topic=a&since=12.5");
  });

  it("formats timestamps", () => {
    assert.equal(formatTime(null), "–");
    assert.equal(formatTime(undefined), "–");
    assert.equal(formatTime(new Date(2026, 11, 2, 9, 4, 5).getTime() / 1000), "2026-12-02 09:04:05");
  });

  it("lets a topic wrap after each level", () => {
    const el = document.createElement("span");
    el.append(...breakableTopic("lab1/dmm/voltage"));
    assert.equal(el.innerHTML, "lab1<wbr>/dmm<wbr>/voltage");
    assert.deepEqual(breakableTopic("voltage"), ["voltage"]);
  });

  it("reads the preselected topics", () => {
    setupDom(["a", "b"]);
    assert.deepEqual(readSelectedTopics(document), ["a", "b"]);
    setupDom();
    assert.deepEqual(readSelectedTopics(document), []);
  });
});

describe("live page sidebar", () => {
  it("groups channels by sensor and marks disabled ones", async () => {
    const { root } = await setup();
    const groups = [...root.querySelectorAll(".live-group__label")].map((el) => el.textContent);
    assert.deepEqual(groups, ["HP 3458A DMM", "Humidity bricklet", "PID controller 1", "Not in config database"]);
    const output = rowOf(root, "lab1/pid/output");
    assert.ok(output.classList.contains("is-disabled"));
    assert.ok(output.querySelector(".state-icon--disabled svg[aria-label='Sensor disabled']"));
    assert.equal(output.querySelector(".live-swatch"), null);
    assert.equal(output.querySelector(".live-channel__value").textContent, "no data");
    assert.ok(output.querySelector(".live-channel__value--empty"));
    const pressure = rowOf(root, "lab2/pressure");
    assert.ok(!pressure.classList.contains("is-disabled"));
    assert.equal(pressure.querySelector(".live-channel__value").textContent, "1.0132e3 hPa");
    assert.match(pressure.title, /^Rate: 0\.5 msg\/s · Last: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/);
    assert.equal(root.querySelector(".live-side__count").textContent, "6 known · 3 plotted");
  });

  it("plots no channel without ?topic=", async () => {
    const { page, urls, root } = await setup({ preset: [] });
    assert.deepEqual(page.store.selected, []);
    assert.equal(urls.at(-1) ?? "/live/", "/live/");
    assert.equal(root.querySelector(".live-empty").hidden, false);
    assert.equal(root.querySelector(".live-swatch--on"), null);
  });

  it("plots the channels of ?topic= and keeps them in the URL", async () => {
    const { page, urls, root } = await setup();
    assert.deepEqual(page.store.selected, PLOTTED);
    assert.equal(urls.at(-1), "/live/?topic=lab1%2Fdmm%2Fvoltage&topic=lab1%2Fhumidity&topic=lab1%2Ftemperature");
    const voltage = rowOf(root, "lab1/dmm/voltage");
    assert.equal(voltage.querySelector("input").checked, true);
    assert.equal(voltage.querySelector(".live-swatch").style.background, "rgb(255, 45, 33)");
    assert.ok(voltage.querySelector(".live-swatch--on"));
    assert.equal(rowOf(root, "lab2/pressure").querySelector(".live-swatch--on"), null);
  });

  it("uses the preselected topics, including unknown ones", async () => {
    const { page, root } = await setup({ preset: ["lab9/unknown", "lab1/humidity"] });
    assert.deepEqual(page.store.selected, ["lab9/unknown", "lab1/humidity"]);
    assert.equal(rowOf(root, "lab9/unknown").querySelector(".live-channel__value").textContent, "no data");
    assert.deepEqual(lastSource().topics, ["lab9/unknown", "lab1/humidity"]);
  });

  it("toggles channels with the checkboxes", async () => {
    const { page, root, urls, flush } = await setup();
    const first = lastSource();
    first.emit("open");
    const pressure = rowOf(root, "lab2/pressure").querySelector("input");
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    assert.ok(first.closed);
    assert.equal(page.toolbar.statusEl.textContent, "Streaming from MQTT", "subscribed again on the open socket");
    assert.deepEqual(page.store.selected.at(-1), "lab2/pressure");
    assert.equal(page.store.colours.get("lab2/pressure"), "#ff8a82");
    const humidity = rowOf(root, "lab1/humidity").querySelector("input");
    humidity.checked = false;
    humidity.dispatchEvent(new Event("change"));
    assert.deepEqual(page.store.selected, ["lab1/dmm/voltage", "lab1/temperature", "lab2/pressure"]);
    assert.equal(page.store.buffers.has("lab1/humidity"), false);
    assert.match(urls.at(-1), /topic=lab2%2Fpressure$/);
    flush();
    assert.equal(rowOf(root, "lab1/humidity").querySelector("input").checked, false);
  });

  it("filters the channels and hides empty groups", async () => {
    const { root } = await setup({ search: "?hideDisabled=0" });
    const input = root.querySelector("input[type=search]");
    assert.equal(root.querySelector(".search-box .icon--search").getAttribute("aria-hidden"), "true");
    input.value = "pid";
    input.dispatchEvent(new Event("input"));
    const visible = [...root.querySelectorAll(".live-channel")]
      .filter((row) => !row.hidden)
      .map((row) => row.textContent);
    assert.equal(visible.length, 2);
    const hiddenGroups = [...root.querySelectorAll(".live-group")].filter((group) => group.hidden);
    assert.equal(hiddenGroups.length, 3);
    input.value = "humidity bricklet";
    input.dispatchEvent(new Event("input"));
    assert.equal([...root.querySelectorAll(".live-channel")].filter((row) => !row.hidden).length, 2);
  });

  it("filters by the UUID of a sensor that is not in the configuration", async () => {
    const { root } = await setup();
    const input = root.querySelector("input[type=search]");
    input.value = "5A8C3E1F";
    input.dispatchEvent(new Event("input"));
    const visible = [...root.querySelectorAll(".live-channel")].filter((row) => !row.hidden);
    assert.deepEqual(visible, [rowOf(root, "lab2/pressure")]);
  });

  it("says that no channel matches the filter text", async () => {
    const { root } = await setup({ search: "?hideDisabled=0" });
    const input = root.querySelector("input[type=search]");
    const note = root.querySelector(".live-groups + .live-side__note");
    assert.equal(note.hidden, true);
    input.value = " no such topic ";
    input.dispatchEvent(new Event("input"));
    assert.equal([...root.querySelectorAll(".live-group")].filter((group) => !group.hidden).length, 0);
    assert.equal(note.hidden, false);
    // The note names the filter text, trimmed
    assert.ok(note.textContent.includes("no such topic") && !note.textContent.includes(" no such topic "));
    input.value = "pid";
    input.dispatchEvent(new Event("input"));
    assert.equal(note.hidden, true);
  });

  it("folds and unfolds a group", async () => {
    const { root } = await setup();
    const group = groupOf(root, "Humidity bricklet");
    const toggle = group.querySelector(".live-group__toggle");
    const channels = group.querySelector(".live-group__channels");
    assert.equal(toggle.getAttribute("aria-controls"), channels.id);
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.equal(toggle.title, "Hide the channels");
    assert.ok(toggle.querySelector(".icon--chevron-down"));
    toggle.click();
    assert.equal(channels.hidden, true);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    assert.equal(toggle.title, "Show the channels");
    assert.ok(group.classList.contains("is-folded"));
    assert.equal(group.hidden, false, "a folded group keeps its header");
    assert.equal(groupOf(root, "HP 3458A DMM").querySelector(".live-group__channels").hidden, false);
    toggle.click();
    assert.equal(channels.hidden, false);
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.ok(!group.classList.contains("is-folded"));
  });

  it("unfolds the groups while a filter text is typed", async () => {
    const { root } = await setup();
    const channelsOf = (label) => groupOf(root, label).querySelector(".live-group__channels");
    const toggleOf = (label) => groupOf(root, label).querySelector(".live-group__toggle");
    toggleOf("Humidity bricklet").click();
    toggleOf("HP 3458A DMM").click();
    const input = root.querySelector("input[type=search]");
    const type = (text) => {
      input.value = text;
      input.dispatchEvent(new Event("input"));
    };
    type("lab1");
    assert.equal(channelsOf("Humidity bricklet").hidden, false, "the matches are shown");
    assert.equal(toggleOf("Humidity bricklet").getAttribute("aria-expanded"), "true");
    // Folded while filtering, also when the filter text changes
    toggleOf("Humidity bricklet").click();
    type("lab1/");
    assert.equal(channelsOf("Humidity bricklet").hidden, true);
    assert.equal(channelsOf("HP 3458A DMM").hidden, false);
    // The groups folded before the filtering are folded again, when the filter text is cleared
    type(" ");
    assert.equal(channelsOf("Humidity bricklet").hidden, true);
    assert.equal(channelsOf("HP 3458A DMM").hidden, true);
    toggleOf("HP 3458A DMM").click();
    type("");
    assert.equal(channelsOf("HP 3458A DMM").hidden, false);
    // Filtering again starts with all groups unfolded
    type("lab");
    assert.equal(channelsOf("Humidity bricklet").hidden, false);
  });

  it("keeps the folded groups when the sidebar is rebuilt", async () => {
    const { page, root } = await setup();
    groupOf(root, "Humidity bricklet").querySelector(".live-group__toggle").click();
    page.sidebar.rebuild();
    assert.equal(groupOf(root, "Humidity bricklet").querySelector(".live-group__channels").hidden, true);
    assert.equal(groupOf(root, "HP 3458A DMM").querySelector(".live-group__channels").hidden, false);
  });

  it("counts the shown channels of each group", async () => {
    const { root } = await setup({ search: "?hideDisabled=0" });
    const count = (label) => groupOf(root, label).querySelector(".live-group__count").textContent;
    assert.equal(count("Humidity bricklet"), "2");
    assert.equal(count("PID controller 1"), "2");
    const input = root.querySelector("input[type=search]");
    input.value = "temperature";
    input.dispatchEvent(new Event("input"));
    assert.equal(count("Humidity bricklet"), "1");
  });

  it("marks the count of a group with a plotted channel", async () => {
    const { root } = await setup({ search: "?hideDisabled=0" });
    const plotted = (label) =>
      groupOf(root, label).querySelector(".live-group__count").classList.contains("live-group__count--plotted");
    assert.equal(plotted("Humidity bricklet"), true);
    assert.equal(plotted("PID controller 1"), false);
    groupOf(root, "Humidity bricklet").querySelector(".live-group__toggle").click();
    assert.equal(plotted("Humidity bricklet"), true, "also while the group is folded");
    for (const topic of ["lab1/humidity", "lab1/temperature"]) {
      const checkbox = rowOf(root, topic).querySelector("input");
      checkbox.checked = false;
      checkbox.dispatchEvent(new Event("change"));
    }
    assert.equal(plotted("Humidity bricklet"), false);
    const output = rowOf(root, "lab1/pid/output").querySelector("input");
    output.checked = true;
    output.dispatchEvent(new Event("change"));
    assert.equal(plotted("PID controller 1"), true);
  });

  it("points Ctrl+F to the filter field first, pressed again to the browser's search", async () => {
    const { root, page } = await setup();
    const input = root.querySelector("input[type=search]");
    const find = () => {
      const event = new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true, cancelable: true });
      document.body.dispatchEvent(event);
      return event.defaultPrevented;
    };
    input.value = "humidity";
    input.blur();
    assert.equal(find(), true);
    assert.equal(document.activeElement, input);
    assert.equal(input.selectionStart, 0);
    assert.equal(input.selectionEnd, input.value.length);
    assert.equal(find(), false);
    // Gone after destroy()
    input.blur();
    page.destroy();
    assert.equal(find(), false);
    assert.notEqual(document.activeElement, input);
  });

  it("hides the channels of disabled sensors by default, unless they are plotted", async () => {
    const { root, page, urls, listeners } = await setup({ preset: ["lab1/pid/output"] });
    const shown = () =>
      [...root.querySelectorAll(".live-channel")]
        .filter((row) => !row.hidden)
        .map((row) => row.querySelector(".live-channel__topic").textContent);
    const menu = root.querySelector(".live-side .search-box + details.filters");
    const button = menu.querySelector("summary");
    const toggle = menu.querySelector(".filters__option input[data-filter=hideDisabled]");
    assert.equal(button.textContent, "Filters");
    assert.equal(menu.querySelector(".filters__label").textContent, "Hide disabled");
    assert.match(menu.querySelector(".field__hint").textContent, /^Hide disabled sensors$/);
    assert.equal(toggle.checked, true);
    assert.equal(menu.querySelector(".filters__count").hidden, true);
    // The plotted channel of the disabled sensor is shown, the other one is not
    assert.ok(shown().includes("lab1/pid/output"));
    assert.ok(!shown().includes("lab1/pid/setpoint"));
    toggle.checked = false;
    toggle.dispatchEvent(new Event("change"));
    assert.ok(shown().includes("lab1/pid/setpoint"));
    assert.equal(menu.querySelector(".filters__count").textContent, "1");
    assert.equal(urls.at(-1), "/live/?topic=lab1%2Fpid%2Foutput&hideDisabled=0");
    toggle.checked = true;
    toggle.dispatchEvent(new Event("change"));
    assert.ok(!shown().includes("lab1/pid/setpoint"));
    assert.equal(urls.at(-1), "/live/?topic=lab1%2Fpid%2Foutput");
    // Escape closes the dropdown; the plots are untouched
    menu.open = true;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    assert.equal(menu.open, false);
    assert.equal(document.activeElement, button);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    assert.deepEqual(page.store.selected, ["lab1/pid/output"]);
    // Stopped: Escape and clicks outside no longer reach it
    page.destroy();
    menu.open = true;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    document.body.dispatchEvent(new Event("click", { bubbles: true }));
    assert.equal(menu.open, true);
    assert.equal(listeners.resize, undefined);
  });

  it("reads the filters of the URL, else the defaults", () => {
    assert.deepEqual(readFilters("", DEFAULT_FILTERS), DEFAULT_FILTERS);
    assert.deepEqual(readFilters("?hideDisabled=0", DEFAULT_FILTERS), { hideDisabled: false });
    assert.deepEqual(readFilters("?hideDisabled=1", DEFAULT_FILTERS), { hideDisabled: true });
    assert.deepEqual(readFilters("?hideDisabled=x", DEFAULT_FILTERS), { hideDisabled: true });
  });

  it("follows the pushed channels and adds new topics", async () => {
    const { root, socket, flush, intervals, fetchFn } = await setup();
    assert.deepEqual(socket.streams, ["channels"]);
    assert.deepEqual(
      intervals.map((entry) => entry.ms),
      [TICK_INTERVAL],
      "nothing is polled",
    );
    let channels = [...CHANNELS.slice(0, 4), channel("lab2/pressure", "hPa", 1000.5, NOW, 3)];
    socket.update("channels", channels);
    flush();
    assert.equal(rowOf(root, "lab2/pressure").querySelector(".live-channel__value").textContent, "1.0005e3 hPa");
    channels = [...channels, channel("lab3/new", "A", 0.000123, NOW)];
    socket.update("channels", channels);
    assert.equal(rowOf(root, "lab3/new").querySelector(".live-channel__value").textContent, "123e-6 A");
    assert.equal(root.querySelector(".live-side__count").textContent, "7 known · 3 plotted");
    assert.equal(fetchFn.calls.filter((call) => call.url === "/api/live/channels/").length, 1);
  });
});

describe("live page data flow", () => {
  it("opens one stream for the selection and pre-fills the buffers from the history", async () => {
    const { page, fetchFn } = await setup();
    assert.equal(dataListens().length, 1);
    assert.deepEqual(lastSource().topics, ["lab1/dmm/voltage", "lab1/humidity", "lab1/temperature"]);
    const history = fetchFn.calls.filter((call) => call.url.startsWith("/api/live/history/"));
    assert.equal(history.length, 1);
    assert.doesNotMatch(history[0].url, /since/);
    assert.deepEqual(
      page.store.buffers.get("lab1/temperature").range(0, -Infinity, Infinity).values,
      [22.3, 22.5, 22.4],
    );
    assert.deepEqual(page.store.buffers.get("lab1/humidity").range(0, -Infinity, Infinity).values, [41, null]);
    assert.equal(page.toolbar.status, "connecting");
    assert.equal(page.toolbar.statusEl.textContent, "Connecting…");
  });

  it("merges stream points with the history without duplicates", async () => {
    const { page, root, flush, clock } = await setup();
    const source = lastSource();
    source.emit("open");
    assert.equal(page.toolbar.statusEl.textContent, "Streaming from MQTT");
    assert.ok(page.toolbar.statusEl.classList.contains("status-dot--ok"));
    clock.ms = (NOW + 1) * 1000;
    source.emit("data", [
      { topic: "lab1/temperature", timestamp: NOW - 2, value: 99, unit: "°C" },
      { topic: "lab1/temperature", timestamp: NOW + 0.5, value: 22.45, unit: "°C" },
      { topic: "lab1/humidity", timestamp: NOW + 0.5, value: null, unit: "%" },
      { topic: "lab1/other", timestamp: NOW + 0.5, value: 1, unit: "" },
    ]);
    assert.deepEqual(
      page.store.buffers.get("lab1/temperature").range(0, -Infinity, Infinity).values,
      [22.3, 22.5, 22.4, 22.45],
    );
    source.emit("data", []);
    flush();
    assert.equal(rowOf(root, "lab1/temperature").querySelector(".live-channel__value").textContent, "22.45 °C");
    assert.equal(rowOf(root, "lab1/humidity").querySelector(".live-channel__value").textContent, "–");
  });

  it("shows the stream as closed without the socket of the page", async () => {
    const { page } = await setup({ withSocket: false });
    assert.equal(page.store.selected.length, 3);
    assert.equal(page.toolbar.statusEl.textContent, "Stream closed");
  });

  it("shows reconnects and fills the gap from the history afterwards", async () => {
    const { page, fetchFn, reports } = await setup();
    const source = lastSource();
    source.emit("open");
    source.emit("error");
    assert.deepEqual(reports, ["ok", "lost"], "the header checks the connection");
    assert.equal(page.toolbar.statusEl.textContent, "Reconnecting…");
    assert.ok(page.toolbar.statusEl.classList.contains("status-dot--error"));
    const before = fetchFn.calls.length;
    source.emit("open");
    await settle();
    const urls = fetchFn.calls.slice(before).map((call) => call.url);
    assert.equal(urls.length, 1);
    assert.match(urls[0], new RegExp(`since=${NOW - 10}$`));
    source.emit("open"); // a plain open does not reload
    assert.equal(fetchFn.calls.length, before + 1);
    source.emit("closed");
    assert.equal(page.toolbar.statusEl.textContent, "Stream closed");
  });

  it("requests fresh topics without since and known topics with since", async () => {
    const { page, root, fetchFn } = await setup({ preset: ["lab1/temperature", "lab9/none"] });
    const before = fetchFn.calls.length;
    const pressure = rowOf(root, "lab2/pressure").querySelector("input");
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    await settle();
    const urls = fetchFn.calls.slice(before).map((call) => call.url);
    assert.deepEqual(urls, [
      "/api/live/history/?topic=lab9%2Fnone&topic=lab2%2Fpressure",
      `/api/live/history/?topic=lab1%2Ftemperature&since=${NOW - 2}`,
    ]);
    assert.equal(page.store.unitOf("lab2/pressure"), "hPa");
    assert.equal(page.store.unitOf("lab9/none"), null);
  });

  it("plots at most 20 channels", async () => {
    // E.g. an old bookmark of all the channels of a Kraken node
    const many = ["lab1/temperature", ...Array.from({ length: 24 }, (_, i) => `rack/ch${String(i).padStart(2, "0")}`)];
    const { page, root, fetchFn } = await setup({ preset: many });
    const [, limit] = root.querySelectorAll(".live-main .alert");
    assert.deepEqual(page.store.selected, many.slice(0, 20));
    assert.equal(limit.hidden, false);
    assert.equal(
      limit.textContent,
      "Plotting the first 20 of 25 channels. At most 20 channels can be plotted at once.",
    );
    const history = fetchFn.calls.filter((call) => call.url.startsWith("/api/live/history/"));
    assert.ok(history.every((call) => new URL(call.url, "http://localhost").searchParams.getAll("topic").length <= 20));

    // A 21st channel is refused
    const pressure = rowOf(root, "lab2/pressure").querySelector("input");
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    await settle();
    assert.equal(pressure.checked, false);
    assert.equal(page.store.selected.length, 20);
    assert.equal(limit.textContent, "At most 20 channels can be plotted at once. Deselect a channel first.");

    // Deselecting one makes room and hides the notice
    const first = rowOf(root, "lab1/temperature").querySelector("input");
    first.checked = false;
    first.dispatchEvent(new Event("change"));
    await settle();
    assert.equal(limit.hidden, true);
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    await settle();
    assert.equal(page.store.selected.at(-1), "lab2/pressure");
    assert.equal(page.store.selected.length, 20);
  });

  it("shows overflow notices and reloads the history", async () => {
    const { root, fetchFn } = await setup();
    const alert = root.querySelector(".live-main .alert--warning");
    lastSource().emit("overflow", { dropped: 0 });
    assert.equal(alert.hidden, true);
    const before = fetchFn.calls.length;
    lastSource().emit("overflow", { dropped: 1500 });
    lastSource().emit("overflow", { dropped: 2000 });
    assert.equal(alert.hidden, false);
    assert.equal(alert.textContent, "3\u202f500 points dropped, the browser is too slow.");
    assert.ok(fetchFn.calls.length > before);
    rowOf(root, "lab1/humidity").querySelector("input").dispatchEvent(new Event("change"));
    assert.equal(alert.hidden, true);
  });

  it("drops old points every tick", async () => {
    const { page, intervals, clock } = await setup();
    const tickEntry = intervals.find((entry) => entry.ms === TICK_INTERVAL);
    clock.ms = (NOW + MAX_AGE - 50) * 1000;
    tickEntry.fn();
    assert.deepEqual(page.store.buffers.get("lab1/temperature").range(0, -Infinity, Infinity).values, [22.5, 22.4]);
  });

  it("closes the stream when nothing is selected", async () => {
    const { page, root, flush } = await setup({ preset: ["lab1/humidity"] });
    const source = lastSource();
    const input = rowOf(root, "lab1/humidity").querySelector("input");
    input.checked = false;
    input.dispatchEvent(new Event("change"));
    assert.ok(source.closed);
    assert.equal(page.stopStream, null);
    assert.equal(page.toolbar.statusEl.textContent, "No channels selected");
    source.emit("error"); // nothing streamed: the state of the socket is not shown
    assert.equal(page.toolbar.statusEl.textContent, "No channels selected");
    assert.equal(page.toolbar.exportButton.disabled, true);
    flush();
    assert.equal(root.querySelector(".live-empty").hidden, false);
    assert.deepEqual(statsRows(root), [["No channels selected."]]);
    assert.ok(FakeUPlot.instances.every((chart) => chart.destroyed));
  });

  it("reports an expired session on 401 and stops", async () => {
    const unauthorizedRoute = () => jsonResponse({ error: "Authentication required." }, 401);
    const { unauthorized, intervals, socket } = await setup({
      routes: { "/api/live/channels/": unauthorizedRoute, "/api/topology/graph/": unauthorizedRoute },
    });
    assert.equal(unauthorized.length, 1);
    assert.equal(intervals.length, 0);
    assert.deepEqual(socket.streams, []);
    assert.equal(dataListens().length, 0);
  });

  it("shows load errors and works without the configuration database", async () => {
    const down = () =>
      jsonResponse(
        { error: "MongoDB is not reachable.", details: "localhost:27017: [Errno 111] Connection refused" },
        503,
      );
    const { root, page } = await setup({ routes: { "/api/topology/graph/": down, "/api/live/history/": down } });
    const [overflow, limit, config, error] = root.querySelectorAll(".live-main .alert");
    assert.equal(limit.hidden, true);
    assert.equal(overflow.hidden, true);
    assert.equal(config.hidden, false);
    assert.equal(
      config.textContent,
      "Channels are not grouped by sensor, the configuration could not be loaded: MongoDB is not reachable.",
    );
    assert.equal(error.textContent, "Could not load the history: MongoDB is not reachable.");
    const groups = [...root.querySelectorAll(".live-group__label")].map((el) => el.textContent);
    assert.deepEqual(groups, ["Not in config database"]);
    // The channels of the URL are plotted without the graph, too
    assert.deepEqual(page.store.selected, PLOTTED);
  });

  it("shows the details of a rejected request", async () => {
    const invalid = () =>
      jsonResponse(
        {
          error: "Invalid query parameter.",
          details: "'lab/V+' is not a valid topic filter. '+' must occupy an entire level.",
        },
        400,
      );
    const { root } = await setup({ routes: { "/api/live/history/": invalid } });
    const error = root.querySelectorAll(".live-main .alert")[3];
    assert.equal(error.hidden, false);
    assert.equal(
      error.textContent,
      "Could not load the history: Invalid query parameter. 'lab/V+' is not a valid topic filter. " +
        "'+' must occupy an entire level.",
    );
  });

  it("starts with an empty list if the channels cannot be loaded", async () => {
    const { root, page } = await setup({ preset: [], routes: { "/api/live/channels/": () => jsonResponse("", 500) } });
    assert.equal(
      root.querySelectorAll(".live-main .alert--error")[0].textContent,
      "Could not load the channels: Request failed (500)",
    );
    assert.deepEqual(page.store.selected, []);
    assert.equal(root.querySelectorAll(".live-channel").length, 5);
  });
});

describe("live page plots", () => {
  it("draws one chart per unit pair with the theme and palette", async () => {
    const { root } = await setup({ preset: ["lab1/temperature", "lab1/humidity", "lab1/dmm/voltage"] });
    assert.equal(FakeUPlot.instances.length, 2);
    const [first, second] = FakeUPlot.instances;
    assert.deepEqual(
      first.opts.series.slice(1).map((series) => [series.label, series.scale, series.stroke]),
      [
        ["lab1/temperature", "y0", "#ff2d21"],
        ["lab1/humidity", "y1", "#ffffff"],
      ],
    );
    assert.equal(first.opts.series[1].spanGaps, false);
    assert.equal(first.opts.axes.length, 3);
    assert.equal(first.opts.axes[2].side, 1);
    assert.equal(first.opts.axes[2].grid.show, false);
    assert.equal(first.opts.height, CHART_HEIGHT);
    assert.equal(first.opts.width, 300);
    assert.equal(second.opts.series[1].stroke, "#ffbc40");
    // Like Grafana: a crosshair with both lines, the values in the tooltip, only the names in the legend below the plot
    assert.equal(first.opts.cursor.y, undefined);
    assert.deepEqual(first.opts.legend, { show: true, live: false, isolate: true });
    assert.equal(first.opts.plugins.length, 1);
    assert.equal(
      first.opts.series.some((series) => "value" in series),
      false,
    );
    const titles = [...root.querySelectorAll(".live-chart__title")].map((el) => el.textContent);
    assert.deepEqual(titles, ["°C (left axis) & % (right axis)", "V"]);
    assert.equal(first.el.getAttribute("role"), "img");
    assert.match(first.el.getAttribute("aria-label"), /lab1\/temperature, lab1\/humidity/);
    // Data: aligned timestamps, null gaps of the humidity
    assert.deepEqual(first.data[0], [NOW - 100, NOW - 90, NOW - 50, NOW - 3, NOW - 2]);
    assert.deepEqual(first.data[2], [undefined, 41, undefined, null, undefined]);
    // The x range is the visible window
    assert.deepEqual(first.opts.scales.x.range(), [NOW - DEFAULT_WINDOW, NOW]);
  });

  it("formats axes and tooltip values, the ticks always with the values themselves", async () => {
    const { root } = await setup({ preset: ["lab1/temperature", "lab1/dmm/voltage"] });
    const chart = FakeUPlot.instances[0];
    const note = root.querySelector(".live-chart__note");
    const [xAxis, left, right] = chart.opts.axes;
    assert.equal(xAxis.values(chart, [0, 60]).length, 2);
    assert.deepEqual(left.values(chart, [0, 0.5, 1]), ["0.0", "0.5", "1.0"]);
    // No offset for a tiny range: the ticks show the values, the note stays
    assert.deepEqual(right.values(chart, [9.99987, 9.99988]), ["9.99987", "9.99988"]);
    assert.equal(note.textContent, "auto-scale");
    assert.equal(left.size(chart, ["-130"]), 44);
    assert.equal(tooltipOf(chart, 1, 22.4).time, formatTime(NOW));
    assert.deepEqual(tooltipOf(chart, 1, 22.4).labels, ["lab1/temperature", "lab1/dmm/voltage"]);
    assert.equal(tooltipOf(chart, 2, 9.99987).value, "9.99987 V"); // each value with its own unit
    assert.equal(tooltipOf(chart, 1, 22.4).value, "22.4 °C");
    assert.equal(tooltipOf(chart, 1, null).value, "–");
  });

  it("labels charts of channels without unit", async () => {
    const { root, flush } = await setup({ preset: ["lab9/none"] });
    assert.equal(root.querySelector(".live-chart__title").textContent, "no unit");
    const chart = FakeUPlot.instances[0];
    assert.equal(tooltipOf(chart, 1, 3).value, "3");
    lastSource().emit("data", [{ topic: "lab9/none", timestamp: NOW, value: 3, unit: null }]);
    flush();
    assert.equal(rowOf(root, "lab9/none").querySelector(".live-channel__value").textContent, "3");
  });

  it("throttles redraws to one per animation frame", async () => {
    const { frames, flush, clock } = await setup();
    const chart = FakeUPlot.instances[0];
    const calls = chart.setDataCalls;
    clock.ms = (NOW + 5) * 1000;
    for (let i = 1; i <= 5; i++) {
      lastSource().emit("data", [{ topic: "lab1/dmm/voltage", timestamp: NOW + i, value: 9.99987, unit: "V" }]);
    }
    assert.equal(frames.length, 1);
    flush();
    assert.equal(chart.setDataCalls, calls + 1);
    assert.equal(chart.data[0].at(-1), NOW + 5);
    flush();
    assert.equal(chart.setDataCalls, calls + 1);
  });

  it("uses the configured unit of a channel until a message names one", async () => {
    const graph = structuredClone(GRAPH);
    graph.nodes.find((node) => node.data?.topic === "lab1/pid/output").data.unit = "°C";
    const { root, flush } = await setup({
      preset: ["lab1/temperature", "lab1/pid/output"],
      routes: { "/api/topology/graph/": graph },
    });
    const titles = () => [...root.querySelectorAll(".live-chart__title")].map((el) => el.textContent);
    assert.deepEqual(titles(), ["°C"]);
    lastSource().emit("data", [{ topic: "lab1/pid/output", timestamp: NOW, value: 1, unit: "A" }]);
    flush();
    assert.deepEqual(titles(), ["°C (left axis) & A (right axis)"]);
  });

  it("rebuilds the charts when the units change and keeps the chart order", async () => {
    const { root, flush } = await setup({ preset: ["lab9/none", "lab1/temperature"] });
    assert.equal(FakeUPlot.instances.length, 1);
    lastSource().emit("data", [{ topic: "lab9/none", timestamp: NOW, value: 1, unit: "A" }]);
    flush(); // the unit of lab9/none is known now: the chart is rebuilt
    assert.equal(FakeUPlot.instances.length, 2);
    assert.ok(FakeUPlot.instances[0].destroyed);
    const pressure = rowOf(root, "lab2/pressure").querySelector("input");
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    const humidity = rowOf(root, "lab1/humidity").querySelector("input");
    humidity.checked = true;
    humidity.dispatchEvent(new Event("change"));
    flush();
    const titles = [...root.querySelectorAll(".live-chart__title")].map((el) => el.textContent);
    assert.deepEqual(titles, ["A (left axis) & °C (right axis)", "hPa (left axis) & % (right axis)"]);
    humidity.checked = false;
    humidity.dispatchEvent(new Event("change"));
    const first = root.querySelector(".live-chart__title");
    const temperature = rowOf(root, "lab9/none").querySelector("input");
    temperature.checked = false;
    temperature.dispatchEvent(new Event("change"));
    flush();
    const after = [...root.querySelectorAll(".live-chart__title")].map((el) => el.textContent);
    assert.deepEqual(after, ["°C (left axis) & hPa (right axis)"]);
    assert.ok(!root.contains(first));
  });

  it("keeps the chart order when an earlier chart is rebuilt", async () => {
    const { root, flush } = await setup({
      preset: ["lab1/temperature", "lab1/humidity", "lab1/dmm/voltage", "lab2/pressure"],
    });
    const later = root.querySelectorAll(".live-chart")[1];
    const setpoint = rowOf(root, "lab1/pid/setpoint").querySelector("input");
    setpoint.checked = true;
    setpoint.dispatchEvent(new Event("change"));
    flush();
    const charts = [...root.querySelectorAll(".live-chart")];
    assert.equal(charts[1], later);
    assert.deepEqual(
      charts.map((el) => el.querySelector(".live-chart__title").textContent),
      ["°C (left axis) & % (right axis)", "V (left axis) & hPa (right axis)"],
    );
    assert.equal(FakeUPlot.instances.at(-1).opts.series.length, 4);
  });

  it("switches the time window", async () => {
    const { root, flush } = await setup({ preset: ["lab1/dmm/voltage"] });
    const buttons = [...root.querySelectorAll(".button-group button")];
    assert.deepEqual(
      buttons.map((button) => button.getAttribute("aria-pressed")),
      ["false", "true", "false", "false"],
    );
    assert.equal(root.querySelector(".live-stats caption").textContent, "Statistics over the 5 min window");
    // The column names of the values, shown above each value on phones
    const labels = [...root.querySelector(".live-stats tbody tr").querySelectorAll("td")].map((td) => td.dataset.label);
    assert.deepEqual(labels, ["Last", "Mean", "Std dev", "Min", "Max", "Points"]);
    buttons[3].click();
    flush();
    assert.deepEqual(
      buttons.map((button) => button.getAttribute("aria-pressed")),
      ["false", "false", "false", "true"],
    );
    assert.equal(root.querySelector(".live-stats caption").textContent, "Statistics over the 1 h window");
    assert.deepEqual(FakeUPlot.instances[0].opts.scales.x.range(), [NOW - 3600, NOW]);
  });

  it("keeps the time window in the URL, without the default", async () => {
    const { root, urls, win, flush } = await setup({ preset: ["lab1/dmm/voltage"] });
    assert.deepEqual(urls, ["/live/?topic=lab1%2Fdmm%2Fvoltage"]);
    const buttons = [...root.querySelectorAll(".button-group button")];
    buttons[0].click();
    flush();
    assert.equal(urls.at(-1), "/live/?topic=lab1%2Fdmm%2Fvoltage&window=60");
    // A change of the selection keeps the window
    const pressure = rowOf(root, "lab2/pressure").querySelector("input");
    pressure.checked = true;
    pressure.dispatchEvent(new Event("change"));
    assert.equal(urls.at(-1), "/live/?window=60&topic=lab1%2Fdmm%2Fvoltage&topic=lab2%2Fpressure");
    buttons[1].click();
    assert.doesNotMatch(win.location.search, /window/);
    assert.equal(urls.length, 4, "no new history entries: the URL is replaced");
  });

  it("restores the time window of the URL after a reload", async () => {
    const { root, page } = await setup({
      preset: ["lab1/dmm/voltage"],
      search: "?topic=lab1%2Fdmm%2Fvoltage&window=900",
    });
    assert.equal(page.windowSeconds, 900);
    const pressed = [...root.querySelectorAll(".button-group button")].map((b) => b.getAttribute("aria-pressed"));
    assert.deepEqual(pressed, ["false", "false", "true", "false"]);
    assert.equal(root.querySelector(".live-stats caption").textContent, "Statistics over the 15 min window");
    assert.deepEqual(FakeUPlot.instances[0].opts.scales.x.range(), [NOW - 900, NOW]);
  });

  it("reads only the offered time windows from the URL", () => {
    assert.equal(readWindow("?window=3600"), 3600);
    assert.equal(readWindow("window=60"), 60);
    for (const search of ["", "?window=", "?window=120", "?window=60.0", "?window=abc", "?window=-60"]) {
      assert.equal(readWindow(search), DEFAULT_WINDOW, search);
    }
  });

  it("freezes the plots while paused but keeps buffering", async () => {
    const { page, root, flush, clock, intervals } = await setup({ preset: ["lab1/dmm/voltage"] });
    const chart = FakeUPlot.instances[0];
    const pause = root.querySelector(".live-pause");
    assert.equal(pause.getAttribute("aria-label"), "Pause plots");
    pause.click();
    assert.equal(pause.getAttribute("aria-pressed"), "true");
    assert.equal(pause.textContent, "Resume");
    flush();
    const calls = chart.setDataCalls;
    assert.match(root.querySelector(".live-stats caption").textContent, /\(paused\)$/);
    clock.ms = (NOW + 10) * 1000;
    lastSource().emit("data", [{ topic: "lab1/dmm/voltage", timestamp: NOW + 9, value: 1, unit: "V" }]);
    intervals.find((entry) => entry.ms === TICK_INTERVAL).fn();
    flush();
    assert.equal(chart.setDataCalls, calls);
    assert.equal(page.store.buffers.get("lab1/dmm/voltage").newest, NOW + 9);
    assert.equal(rowOf(root, "lab1/dmm/voltage").querySelector(".live-channel__value").textContent, "1 V");
    root.querySelector(".button-group button").click(); // a window change redraws the frozen window
    flush();
    assert.equal(chart.setDataCalls, calls + 1);
    assert.deepEqual(chart.opts.scales.x.range(), [NOW - 60, NOW]);
    pause.click();
    assert.equal(pause.getAttribute("aria-pressed"), "false");
    assert.equal(pause.textContent, "Pause");
    flush();
    assert.equal(chart.setDataCalls, calls + 2);
    assert.deepEqual(chart.opts.scales.x.range(), [NOW + 10 - 60, NOW + 10]);
  });

  it("resizes the charts on window resize", async () => {
    const { listeners, flush, page, win } = await setup();
    const source = lastSource();
    listeners.resize();
    listeners.resize();
    flush();
    assert.deepEqual(FakeUPlot.instances[0].sizes, [{ width: 300, height: CHART_HEIGHT }]);
    page.destroy();
    assert.equal(listeners.resize, undefined);
    assert.ok(FakeUPlot.instances.every((chart) => chart.destroyed));
    assert.ok(source.closed);
    assert.ok(win);
  });

  it("shows the statistics of the visible window", async () => {
    const { root } = await setup({ preset: ["lab1/temperature", "lab1/humidity", "lab1/dmm/voltage"] });
    assert.deepEqual(statsRows(root), [
      ["lab1/temperature °C", "22.4", "22.4", "0.1", "22.3", "22.5", "3"],
      ["lab1/humidity %", "–", "41", "–", "41", "41", "2"],
      ["lab1/dmm/voltage V", "9.99988", "9.99988", "–", "9.99988", "9.99988", "1"],
    ]);
    const swatch = root.querySelector(".live-stats tbody .live-swatch");
    assert.equal(swatch.style.background, "rgb(255, 45, 33)");
  });

  it("shows the tooltip values with the precision of the statistics row", async () => {
    const { root, flush, clock, intervals } = await setup({ preset: ["lab1/temperature", "lab2/pressure"] });
    const chart = FakeUPlot.instances[0]; // °C on the left axis, hPa on the right one
    const tooltip = (index, value) => tooltipOf(chart, index, value).value;
    const temperature = 1;
    const pressure = 2;
    // Std dev 0.1: one decimal, like the statistics row; the newest point shows the text of the "Last" cell
    assert.equal(tooltip(temperature, 22.4117), "22.4 °C");
    assert.equal(tooltip(temperature, 22.4), `${statsRows(root)[0][1]} °C`);
    assert.equal(tooltip(temperature, null), "–");
    assert.equal(tooltip(temperature, undefined), "–");
    assert.equal(tooltip(temperature, NaN), "–");
    // A single point has no std dev: 6 significant digits, in engineering notation from 1000 up
    assert.equal(tooltip(pressure, 1013.2468), "1.01325e3 hPa");
    // The 1 min window holds 22.5 and 22.4: std dev 0.071, two decimals
    root.querySelector(".button-group button").click();
    flush();
    assert.equal(FakeUPlot.instances.length, 1); // the same chart reads the new precision
    assert.equal(tooltip(temperature, 22.4117), "22.41 °C");
    // A minute later the window holds two new points only: std dev 0.0071, three decimals
    clock.ms = (NOW + 60) * 1000;
    lastSource().emit("data", [
      { topic: "lab1/temperature", timestamp: NOW + 55, value: 22.41, unit: "°C" },
      { topic: "lab1/temperature", timestamp: NOW + 59, value: 22.42, unit: "°C" },
    ]);
    intervals.find((entry) => entry.ms === TICK_INTERVAL).fn();
    flush();
    assert.equal(tooltip(temperature, 22.4117), "22.412 °C");
    assert.equal(statsRows(root)[0][1], "22.420");
    assert.equal(tooltip(temperature, 22.42), "22.420 °C");
  });

  it("shows an overlay and 'no data' for a time window without points", async () => {
    // lab2/pressure has one point 5 s ago, lab1/dmm/voltage one 10 s ago (the other is older than an hour)
    const { root, flush, clock, intervals } = await setup({
      preset: ["lab1/dmm/voltage", "lab2/pressure", "lab1/temperature"],
    });
    const overlays = () =>
      [...root.querySelectorAll(".live-chart")].map((card) => card.querySelector(".live-chart__nodata").hidden);
    const nodata = root.querySelector(".live-chart__nodata");
    assert.equal(nodata.textContent, NO_DATA_TEXT);
    assert.equal(nodata.style.height, `${CHART_HEIGHT}px`);
    assert.deepEqual(overlays(), [true, true]);
    // 2 min later the 1 min window is empty for the V & hPa chart, °C still has no newer point either
    clock.ms = (NOW + 120) * 1000;
    root.querySelector(".button-group button").click();
    flush();
    assert.deepEqual(overlays(), [false, false]);
    assert.equal(FakeUPlot.instances.length, 2); // the charts are kept
    assert.ok(FakeUPlot.instances.every((chart) => !chart.destroyed));
    assert.deepEqual(statsRows(root), [
      ["lab1/dmm/voltage V", "no data", "0"],
      ["lab2/pressure hPa", "no data", "0"],
      ["lab1/temperature °C", "no data", "0"],
    ]);
    assert.equal(root.querySelector(".live-stats__nodata").getAttribute("colspan"), "5");
    // A point of one channel removes the overlay of its chart only
    lastSource().emit("data", [{ topic: "lab2/pressure", timestamp: NOW + 119, value: null, unit: "hPa" }]);
    intervals.find((entry) => entry.ms === TICK_INTERVAL).fn();
    flush();
    assert.deepEqual(overlays(), [true, false]);
    assert.deepEqual(statsRows(root)[1], ["lab2/pressure hPa", "–", "–", "–", "–", "–", "1"]); // a NaN point is data
    assert.deepEqual(statsRows(root)[0], ["lab1/dmm/voltage V", "no data", "0"]);
  });

  it("shows the stream rate", async () => {
    const { root } = await setup({ preset: ["lab1/dmm/voltage", "lab1/humidity", "lab9/none"] });
    const lead = root.querySelector(".page-head__lead");
    assert.equal(lead.textContent, "Connecting… · 3 msg/s · plots grouped by unit · plots paused");
    assert.equal(lead.lastChild.hidden, true);
  });
});

describe("live page with several SIDs per topic", () => {
  it("plots one line per SID and rebuilds the chart for a new SID", async () => {
    const { page, root, flush, clock } = await setup({ preset: ["lab3/wavemeter"] });
    assert.deepEqual(page.store.buffers.get("lab3/wavemeter").sids, [0, 1]);
    const chart = FakeUPlot.instances.at(-1);
    assert.deepEqual(
      chart.opts.series.slice(1).map((series) => [series.label, series.stroke]),
      [
        ["lab3/wavemeter · sid 0", "#ff2d21"], // the colour of the topic
        ["lab3/wavemeter · sid 1", "#ffffff"], // the next free colour
      ],
    );
    // In engineering notation with the precision of the statistics row of the SID (std dev 7.1e12)
    assert.equal(tooltipOf(chart, 2, 2.5512e14).value, "255e12 Hz");
    assert.equal(tooltipOf(chart, 1, 1.6e14).value, `${statsRows(root)[0][1]} Hz`);
    assert.deepEqual(chart.data, [
      [NOW - 20, NOW - 10],
      [1.5e14, 1.6e14],
      [2.5e14, 2.6e14],
    ]);
    assert.match(chart.el.getAttribute("aria-label"), /^Plot of lab3\/wavemeter · sid 0, lab3\/wavemeter · sid 1\./);
    assert.deepEqual(
      statsRows(root).map((row) => row[0]),
      ["lab3/wavemeter · sid 0 Hz", "lab3/wavemeter · sid 1 Hz"],
    );
    const swatches = [...root.querySelectorAll(".live-stats tbody .live-swatch")].map((el) => el.style.background);
    assert.deepEqual(swatches, ["rgb(255, 45, 33)", "rgb(255, 255, 255)"]);

    // A burst of the stream with a new SID: the chart is created again with a third line
    const source = lastSource();
    clock.ms = (NOW + 1) * 1000;
    source.emit("data", [
      { topic: "lab3/wavemeter", timestamp: NOW, value: 1.7e14, unit: "Hz", sid: 0 },
      { topic: "lab3/wavemeter", timestamp: NOW, value: 2.7e14, unit: "Hz", sid: 1 },
      { topic: "lab3/wavemeter", timestamp: NOW, value: 3.7e14, unit: "Hz", sid: 2 },
      { topic: "lab9/other", timestamp: NOW, value: 1, unit: "" }, // not plotted
    ]);
    // no sid: SID 0
    source.emit("data", [{ topic: "lab3/wavemeter", timestamp: NOW + 0.5, value: 1.8e14, unit: "Hz" }]);
    flush();
    assert.ok(chart.destroyed);
    const rebuilt = FakeUPlot.instances.at(-1);
    assert.deepEqual(
      rebuilt.opts.series.slice(1).map((series) => series.label),
      ["lab3/wavemeter · sid 0", "lab3/wavemeter · sid 1", "lab3/wavemeter · sid 2"],
    );
    assert.equal(rebuilt.opts.series[2].stroke, "#ffffff"); // a known SID keeps its colour
    assert.equal(rebuilt.opts.series[3].stroke, "#ffbc40");
    assert.deepEqual(rebuilt.data.at(-1), [undefined, undefined, 3.7e14, undefined]);
    assert.equal(rowOf(root, "lab3/wavemeter").querySelector(".live-channel__value").textContent, "180e12 Hz");
    // The backfill starts at the oldest newest point of the SIDs
    assert.equal(page.store.buffers.get("lab3/wavemeter").newest, NOW);

    // Deselecting the topic forgets the colours of its SIDs
    const input = rowOf(root, "lab3/wavemeter").querySelector("input");
    input.checked = false;
    input.dispatchEvent(new Event("change"));
    assert.equal(page.store.sidColours.has("lab3/wavemeter"), false);
  });

  it("exports the SID of every row", async () => {
    const { page } = await setup({ preset: ["lab3/wavemeter"] });
    const csv = toCSV(page.store.visibleSeries(page.view()));
    assert.ok(csv.includes('"lab3/wavemeter",0,150000000000000,"Hz"'));
    assert.ok(csv.includes('"lab3/wavemeter",1,250000000000000,"Hz"'));
  });
});

describe("live page CSV export", () => {
  it("downloads the visible window", async () => {
    const { page, root, timeouts } = await setup({ preset: ["lab1/temperature", "lab9/none"] });
    const blobs = [];
    const revoked = [];
    const clicks = [];
    page.deps.BlobClass = class {
      constructor(parts, options) {
        blobs.push({ parts, options });
      }
    };
    page.deps.urlApi = { createObjectURL: () => "blob:1", revokeObjectURL: (url) => revoked.push(url) };
    const button = [...root.querySelectorAll("button")].find((el) => el.textContent === "Export CSV");
    assert.equal(button.disabled, false);
    const originalClick = HTMLElement.prototype.click;
    HTMLElement.prototype.click = function click() {
      if (this.tagName === "A") {
        clicks.push([this.getAttribute("href"), this.getAttribute("download"), this.isConnected]);
      } else {
        originalClick.call(this);
      }
    };
    try {
      button.click();
    } finally {
      HTMLElement.prototype.click = originalClick;
    }
    assert.equal(clicks.length, 1);
    assert.equal(clicks[0][0], "blob:1");
    assert.match(clicks[0][1], /^kraken-live-\d{8}-\d{6}\.csv$/);
    assert.equal(clicks[0][2], true);
    assert.equal(document.querySelector("a[download]"), null);
    assert.equal(blobs[0].options.type, "text/csv;charset=utf-8");
    const lines = blobs[0].parts[0].trim().split("\r\n");
    assert.equal(lines[0], "timestamp,topic,sid,value,unit");
    assert.equal(lines.length, 4);
    assert.match(lines[1], /,"lab1\/temperature",0,22.3,"°C"$/);
    timeouts[0].fn();
    assert.deepEqual(revoked, ["blob:1"]);
  });
});

async function withGlobals(globals, fn) {
  const saved = {};
  for (const [key, value] of Object.entries(globals)) {
    saved[key] = globalThis[key];
    globalThis[key] = value;
  }
  try {
    return await fn();
  } finally {
    Object.assign(globalThis, saved);
  }
}

const emptyApi = () => fakeFetch({ "/api/live/channels/": [], "/api/topology/graph/": { nodes: [], edges: [] } });

describe("live page without the MQTT broker", () => {
  const broker = { state: "disconnected", connected: false, fail: false };
  const statusRoute = () =>
    broker.fail
      ? jsonResponse({ error: "Bad gateway" }, 502)
      : jsonResponse({ state: broker.state, connected: broker.connected });
  const notice = (root) => root.querySelector(".live-unavailable");
  const content = (root) => [root.querySelector(".live-side"), root.querySelector(".live-main")];

  beforeEach(() => Object.assign(broker, { state: "disconnected", connected: false, fail: false }));

  it("is disabled until the broker is connected, then loads the data", async () => {
    const { root, page, fetchFn, socket } = await setup({ status: statusRoute });
    assert.equal(notice(root).hidden, false);
    assert.equal(
      notice(root).textContent,
      "Live dataThe MQTT broker is disconnected. The live data is shown again as soon as the broker is connected.",
    );
    assert.deepEqual(
      content(root).map((el) => el.hidden),
      [true, true],
    );
    // Nothing else is loaded: no errors of the configuration or the channels
    assert.deepEqual(
      fetchFn.calls.map((call) => call.url),
      ["/api/live/status/"],
    );
    assert.equal(page.started, false);
    // The server pushes the state of the listener
    assert.deepEqual(socket.streams, ["status"]);
    const push = (state) => socket.update("status", { state, connected: state === "connected" });
    await push("stopped");
    assert.match(notice(root).textContent, /The MQTT broker is stopped\./);
    // The text for users who are no admins
    await socket.update("status", { state: "stopped", connected: false, message: "Down" });
    assert.match(notice(root).textContent, /Down\./);
    assert.doesNotMatch(notice(root).textContent, /stopped/);
    await push("connected");
    await settle();
    assert.equal(page.started, true);
    assert.equal(notice(root).hidden, true);
    assert.deepEqual(
      content(root).map((el) => el.hidden),
      [false, false],
    );
    assert.ok(fetchFn.calls.some((call) => call.url === "/api/live/channels/"));
    // A lost broker disables the page again; when it is back, the page continues without loading everything again
    const calls = fetchFn.calls.length;
    await push("disconnected");
    assert.equal(notice(root).hidden, false);
    assert.deepEqual(
      content(root).map((el) => el.hidden),
      [true, true],
    );
    await push("connected");
    assert.equal(notice(root).hidden, true);
    assert.equal(fetchFn.calls.filter((call) => call.url === "/api/topology/graph/").length, 1);
    assert.equal(fetchFn.calls.length, calls, "nothing is requested again");
    assert.deepEqual(socket.streams, ["status", "channels"]);
    page.destroy();
    assert.deepEqual(socket.streams, []);
  });

  it("waits for the pushed state if the status cannot be loaded", async () => {
    broker.fail = true;
    const { root, page, socket } = await setup({ status: statusRoute });
    // An unreachable server leaves the page as it is (the header reports it)
    assert.equal(notice(root).hidden, true);
    assert.equal(page.started, false);
    await socket.update("status", { state: "connected", connected: true });
    await settle();
    assert.equal(page.started, true);
    page.destroy();
  });

  it("starts at once if the broker is connected", async () => {
    Object.assign(broker, { state: "connected", connected: true });
    const { root, page } = await setup({ status: statusRoute });
    assert.equal(page.started, true);
    assert.equal(notice(root).hidden, true);
    assert.ok(root.querySelector(".live-side input[type='search']"));
    page.destroy();
  });
});

describe("live page mounting", () => {
  it("uses the browser globals by default", async () => {
    const win = {
      location: { pathname: "/live/", search: "", assign: (url) => (win.assigned = url) },
      history: { replaceState: () => {} },
      addEventListener: () => {},
    };
    await withGlobals({ fetch: emptyApi(), requestAnimationFrame: (fn) => fn() }, async () => {
      const page = mount(setupDom([]), { uPlot: FakeUPlot, win, setIntervalFn: () => 0 });
      await page.ready;
      assert.equal(page.deps.fetchFn, globalThis.fetch);
      assert.ok(page.deps.now() > 0);
      const seen = [];
      const listener = (event) => seen.push(event.detail.state);
      document.addEventListener(CONNECTION_EVENT, listener);
      page.deps.onUnauthorized();
      page.deps.report("lost");
      document.removeEventListener(CONNECTION_EVENT, listener);
      assert.deepEqual(seen, ["expired", "lost"]);
      assert.equal(win.assigned, undefined, "no redirect: the header asks to log in again");
      const defaults = mount(setupDom([]), { uPlot: FakeUPlot, setIntervalFn: () => 0 });
      await defaults.ready;
      assert.equal(defaults.deps.win, globalThis.window);
      defaults.destroy();
    });
  });

  it("mounts automatically only when the page is present", async () => {
    document.body.replaceChildren();
    assert.equal(await autoMount(document), null);
    assert.equal(await autoMount(undefined), null);
    setupDom([]);
    await withGlobals({ fetch: emptyApi(), requestAnimationFrame: (fn) => fn() }, async () => {
      const page = await autoMount(document, async () => FakeUPlot);
      assert.equal(page.deps.uPlot, FakeUPlot);
      await page.ready;
      page.destroy();
    });
  });

  it("loads the vendored uPlot", async () => {
    const uPlot = await withGlobals(
      { devicePixelRatio: 1, matchMedia: () => ({ addEventListener() {}, removeEventListener() {} }) },
      loadUPlot,
    );
    assert.equal(typeof uPlot, "function");
  });
});

describe("live page time window", () => {
  /** The accessible names of the warning signs shown, one per chart with a channel that is not plotted. */
  const warnings = (root) =>
    [...root.querySelectorAll(".live-chart__warning")]
      .filter((el) => !el.hidden)
      .map((el) => el.getAttribute("aria-label"));
  const tickNow = (intervals) => intervals.find((entry) => entry.ms === TICK_INTERVAL).fn();

  it("ends the window at the server clock, whatever the timestamps of the sensors", async () => {
    const { page, socket, flush } = await setup({ preset: ["lab1/humidity", "lab1/temperature"] });
    const chart = FakeUPlot.instances[0];
    assert.deepEqual(chart.opts.scales.x.range(), [NOW - DEFAULT_WINDOW, NOW], "the clock of the browser at first");
    socket.clockOffset = 90; // the clock of the browser is 90 s behind the server
    // A sensor whose clock is an hour ahead
    lastSource().emit("data", [{ topic: "lab1/humidity", timestamp: NOW + 3600, value: 40, unit: "%" }]);
    flush();
    assert.equal(page.clock(), NOW + 90);
    assert.deepEqual(chart.opts.scales.x.range(), [NOW + 90 - DEFAULT_WINDOW, NOW + 90]);
    assert.deepEqual(chart.data[0], [NOW - 100, NOW - 90, NOW - 50, NOW - 3, NOW - 2], "the others are still plotted");
  });

  it("uses the clock of the browser without the socket of the page", async () => {
    const { page } = await setup({ withSocket: false });
    assert.equal(page.clock(), NOW);
  });

  it("warns on a chart about the channels that are not plotted, and why", async () => {
    const history = {
      "lab1/temperature": HISTORY["lab1/temperature"],
      // Its clock is ahead: only the older value is plotted
      "lab1/humidity": { unit: "%", timestamps: [NOW - 20, NOW + 42.5], values: [40, 41] },
    };
    const { root, flush, clock, intervals } = await setup({
      preset: ["lab1/humidity", "lab1/temperature", "lab2/pressure", "lab9/none"],
      routes: { "/api/live/history/": historyRoute(history) },
    });
    assert.deepEqual(FakeUPlot.instances[0].data[1], [undefined, undefined, 40, undefined]);
    const signs = [...root.querySelectorAll(".live-chart__warning")];
    assert.equal(signs.length, 2, "one per chart: % & °C, hPa & no unit");
    // lab2/pressure has no point in its buffer yet, but its newest value (the channel list) is in the window
    assert.deepEqual(warnings(root), [
      "Values not plotted: lab1/humidity (Humidity bricklet): timestamps 42 s ahead of the server clock",
      "Values not plotted: lab9/none: no values received",
    ]);
    const [sign] = signs;
    assert.equal(sign.nextElementSibling.textContent, "auto-scale", "in the head of the chart, left of its note");
    assert.equal(sign.getAttribute("role"), "img");
    assert.equal(sign.getAttribute("tabindex"), "0", "the text is also shown on focus");
    assert.ok(sign.querySelector("svg.icon--warning"));
    const text = sign.querySelector(".live-tooltip");
    assert.equal(text.getAttribute("aria-hidden"), "true", "it repeats the accessible name");
    assert.deepEqual(
      [...text.children].map((el) => el.textContent),
      ["Values not plotted", "lab1/humidity (Humidity bricklet): timestamps 42 s ahead of the server clock"],
    );
    assert.equal(sign.closest(".live-chart").querySelector(".live-chart__nodata").hidden, true, "°C is plotted");

    // 500 s later nothing is left in the 5 min window
    clock.ms = (NOW + 500) * 1000;
    tickNow(intervals);
    flush();
    assert.deepEqual(warnings(root), [
      "Values not plotted: lab1/humidity (Humidity bricklet): newest value 2 min older than the window; " +
        "lab1/temperature (Humidity bricklet): newest value 3 min older than the window",
      "Values not plotted: lab2/pressure: newest value 3 min older than the window; lab9/none: no values received",
    ]);
    assert.equal(text.children.length, 3);

    // The signs go when all channels of their chart are plotted again
    lastSource().emit(
      "data",
      ["lab1/humidity", "lab1/temperature", "lab2/pressure"].map((topic) => ({
        topic,
        timestamp: NOW + 499,
        value: 1,
      })),
    );
    flush();
    assert.deepEqual(warnings(root), ["Values not plotted: lab9/none: no values received"]);
    assert.equal(sign.hidden, true);
    lastSource().emit("data", [{ topic: "lab9/none", timestamp: NOW + 499, value: 1 }]);
    flush();
    assert.deepEqual(warnings(root), []);
  });

  it("does not warn about a value that came after the plots were paused", async () => {
    const { root, flush, clock } = await setup({
      preset: ["lab9/none"],
      search: "?window=60",
    });
    assert.deepEqual(warnings(root), ["Values not plotted: lab9/none: no values received"]);
    root.querySelector(".live-pause").click();
    clock.ms = (NOW + 30) * 1000;
    lastSource().emit("data", [{ topic: "lab9/none", timestamp: NOW + 29, value: 40, unit: "%" }]);
    root.querySelectorAll(".button-group button")[1].click(); // redraws the frozen window
    flush();
    assert.deepEqual(warnings(root), []);
  });

  it("waits for the history of a channel before it warns that no values were received", async () => {
    let answer;
    const pending = new Promise((resolve) => (answer = resolve));
    const { page, root, flush } = await setup({
      preset: ["lab9/none", "lab9/other"],
      routes: { "/api/live/history/": () => pending },
    });
    assert.deepEqual(warnings(root), [], "still loading");
    page.toggle("lab9/other", false); // deselected before its history is there
    answer(jsonResponse([]));
    await settle();
    flush();
    assert.deepEqual(warnings(root), ["Values not plotted: lab9/none: no values received"]);
    assert.deepEqual([...page.store.backfilled], ["lab9/none"]);
  });
});
