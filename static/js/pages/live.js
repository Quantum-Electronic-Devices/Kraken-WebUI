/**
 * Live data page: the channel sidebar, one uPlot chart per unit pair, the statistics table and the CSV export.
 *
 * Data flow: on every selection change the stream "data" of the WebSocket of the page (lib/socket.js) is subscribed
 * again, filtered to the selected topics, and then the ring buffers are pre-filled from the history API. Stream and
 * history points are merged by timestamp, so the order of arrival does not matter and nothing is duplicated. After a
 * reconnect or an overflow the history is fetched again with `since` = the oldest "newest point" of the buffers, which
 * fills the gap. Redraws are throttled to one per animation frame; while paused the buffers keep filling but the plots
 * and the statistics are frozen.
 *
 * The time window of the plots ends at the server clock (the clock of the browser plus the offset the socket measures),
 * not at the newest timestamp: a sensor with a wrong clock must not move the window of the other channels. A chart
 * with a selected channel whose values are not plotted (nothing of it falls into the window, or its newest values are
 * ahead of it) shows a warning sign that tells why (live/unplotted.js).
 *
 * A sensor may publish several readings with different SIDs and the same timestamp to one topic. Such a topic stays one
 * channel of the sidebar and the selection, but has a buffer per SID and is plotted as one line per SID.
 *
 * The state of the MQTT listener and the channel list (latest values and rates of the sidebar) are loaded once and
 * then pushed by the server over the WebSocket of the page (lib/socket.js) whenever they change.
 */

import { getJSON } from "../lib/api.js";
import { reportConnection } from "../lib/connection.js";
import { h, icon, s } from "../lib/dom.js";
import { formatDateTime, formatEngineering, formatRate } from "../lib/format.js";
import { filterMenu } from "../lib/filter_menu.js";
import { findInSearchField, replaceQuery } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { DEFAULT_CAPACITY, TopicBuffer } from "../live/buffer.js";
import { MAX_PLOTTED, NOT_IN_CONFIG, groupTopics, indexGraph, matchesFilter } from "../live/channels.js";
import { csvFilename, toCSV } from "../live/csv.js";
import { THEME, axisSize, groupCharts, joinSeries, nextColour, tickLabels, timeTickLabels } from "../live/plots.js";
import { computeStats, formatCount, formatLegend, formatStat, formatStd, statExponent } from "../live/stats.js";
import { tooltipPlugin } from "../live/tooltip.js";
import { plotWarning, unplottedReason } from "../live/unplotted.js";

const WINDOWS = [
  { label: "1 min", seconds: 60 },
  { label: "5 min", seconds: 300 },
  { label: "15 min", seconds: 900 },
  { label: "1 h", seconds: 3600 },
];
export const DEFAULT_WINDOW = 300;
/** Points older than the largest window are dropped from the buffers. */
export const MAX_AGE = 3600;
/** How often old points are dropped and the plots move on (ms); nothing is requested. */
export const TICK_INTERVAL = 1000;
export const CHART_HEIGHT = 220;
export const NO_DATA_TEXT = "No data in this time window";

const STATUS = {
  idle: ["No channels selected", null],
  connecting: ["Connecting…", null],
  connected: ["Streaming from MQTT", "status-dot--ok"],
  reconnecting: ["Reconnecting…", "status-dot--error"],
  closed: ["Stream closed", "status-dot--error"],
};

/** Load the vendored uPlot (not imported statically: it needs a browser with devicePixelRatio). */
export async function loadUPlot() {
  return (await import("../../vendor/uplot/uPlot.esm.js")).default;
}

/** The topics preselected by the server (the ?topic= parameters). */
export function readSelectedTopics(doc) {
  const el = doc.getElementById("live-selected-topics");
  return el ? JSON.parse(el.textContent) : [];
}

/** The time window (seconds) of the ?window= parameter of the page, if it is one of WINDOWS, else DEFAULT_WINDOW. */
export function readWindow(search) {
  const value = new URLSearchParams(search).get("window");
  return WINDOWS.find((option) => String(option.seconds) === value)?.seconds ?? DEFAULT_WINDOW;
}

/** The filters of the channel list and their defaults: the options of its "Filters" dropdown. */
export const DEFAULT_FILTERS = Object.freeze({ hideDisabled: true });

/** The filters of the query string `search` (?<filter>=1 or 0); missing and invalid values give the defaults. */
export function readFilters(search) {
  const params = new URLSearchParams(search);
  return Object.fromEntries(
    Object.entries(DEFAULT_FILTERS).map(([name, fallback]) => {
      const value = params.get(name);
      return [name, value === "1" ? true : value === "0" ? false : fallback];
    }),
  );
}

/** The query string ?topic=a&topic=b[&since=t] (without "?"). */
export function topicQuery(topics, since = null) {
  const params = new URLSearchParams();
  for (const topic of topics) {
    params.append("topic", topic);
  }
  if (since !== null) {
    params.set("since", String(since));
  }
  return params.toString();
}

/** A Unix timestamp as local "YYYY-MM-DD HH:MM:SS", or an en dash. */
export function formatTime(timestamp) {
  return formatDateTime(timestamp, { seconds: true });
}

const unitLabel = (unit) => unit || "no unit";

/** A topic that may wrap after each "/" of its levels, e.g. in the narrow label column of the statistics table. */
export function breakableTopic(topic) {
  return topic.split("/").flatMap((level, i) => (i ? [h("wbr"), `/${level}`] : [level]));
}

function pauseIcon(paused) {
  const shapes = paused
    ? [s("path", { d: "M6 4l14 8-14 8z" })]
    : [
        s("rect", { x: "5", y: "4", width: "5", height: "16" }),
        s("rect", { x: "14", y: "4", width: "5", height: "16" }),
      ];
  return s(
    "svg",
    { viewBox: "0 0 24 24", fill: "currentColor", class: "live-pause__icon", aria: { hidden: "true" } },
    shapes,
  );
}

class LivePage {
  constructor(root, deps) {
    this.root = root;
    this.deps = deps;
    this.urls = {
      channels: root.dataset.channelsUrl,
      history: root.dataset.historyUrl,
      graph: root.dataset.graphUrl,
      status: root.dataset.statusUrl,
    };
    this.meta = new Map(); // topic -> {uuid, unit, value, timestamp, rate} from the channels API
    this.index = new Map(); // topic -> {group, enabled} from the topology graph
    this.groups = [];
    this.selected = [];
    this.colours = new Map(); // topic -> colour, also of the first SID of the topic
    this.sidColours = new Map(); // topic -> Map(sid -> colour) of the further SIDs of the topic
    this.buffers = new Map(); // topic -> TopicBuffer
    this.backfilled = new Set(); // the selected topics whose history was requested and answered
    this.rows = new Map();
    this.groupEls = [];
    /** The labels of the folded groups of the sidebar. Kept when the sidebar is rebuilt, e.g. by a new channel list. */
    this.folded = new Set();
    /**
     * The groups folded while a filter text is typed. All groups are unfolded, when the filtering starts, so that the
     * matches are shown, and `folded` applies again, when the filter text is cleared.
     */
    this.foldedWhileFiltering = null;
    this.charts = new Map();
    this.precision = new Map(); // line key -> {std, exponent} of its statistics row, for the tooltips of the plots
    this.windowSeconds = readWindow(deps.win.location.search); // kept in the URL, so it survives a reload
    this.filters = readFilters(deps.win.location.search); // likewise
    this.paused = false;
    this.frozenEnd = null;
    this.viewRange = { start: 0, end: 0 };
    this.stopStream = null; // unsubscribes the stream "data"
    this.hadError = false; // the socket was lost: the gap is filled from the history when it is open again
    this.dropped = 0;
    this.frame = null;
    this.pendingPlots = false;
    this.pendingResize = false;
    this.unauthorized = false;
    this.started = false;
    this.brokerState = null; // the state of the MQTT listener while it is not connected, else null
    this.timers = [];
    this.subscriptions = [];
    this.onKeydown = (event) => event.key === "Escape" && this.filterMenu.close();
    this.onResize = () => {
      this.pendingResize = true;
      this.schedule();
    };
    this.build();
  }

  // ---- DOM ----

  build() {
    this.countEl = h("span", { class: "live-side__count" });
    this.filterInput = h("input", {
      type: "search",
      class: "live-filter__input",
      placeholder: "Filter by topic or UUID…",
      on: { input: () => this.applyFilter() },
    });
    this.filterMenu = filterMenu(
      this.deps.doc,
      [
        {
          name: "hideDisabled",
          label: "Hide disabled",
          description: "Hide disabled sensors",
        },
      ],
      DEFAULT_FILTERS,
      this.filters,
      (name, checked) => this.setFilter(name, checked),
    );
    this.groupsEl = h("div", { class: "live-groups" });
    this.noMatchEl = h("p", { class: "live-side__note", role: "status", hidden: true });
    const aside = h(
      "aside",
      { class: "card live-side", aria: { label: "Channels" } },
      h("div", { class: "live-side__head" }, h("h2", {}, "Channels"), this.countEl),
      h(
        "label",
        { class: "live-filter" },
        icon("search"),
        h("span", { class: "visually-hidden" }, "Filter channels"),
        this.filterInput,
      ),
      this.filterMenu.element,
      this.groupsEl,
      this.noMatchEl,
      h(
        "p",
        { class: "live-side__note" },
        "Channels also appear here when data arrives for a topic that is not in the config database.",
      ),
    );

    this.statusEl = h("span", { class: "status-dot", role: "status" });
    this.rateEl = h("span");
    this.pausedEl = h("span", { hidden: true }, " · plots paused");
    this.windowButtons = WINDOWS.map((option) =>
      h(
        "button",
        {
          type: "button",
          class: "button button--small",
          aria: { pressed: String(option.seconds === this.windowSeconds) },
          on: { click: () => this.setWindow(option.seconds) },
        },
        option.label,
      ),
    );
    this.pauseLabel = h("span", {}, "Pause");
    this.pauseButton = h(
      "button",
      {
        type: "button",
        class: "button button--small live-pause",
        aria: { pressed: "false", label: "Pause plots" },
        on: { click: () => this.togglePause() },
      },
      pauseIcon(false),
      this.pauseLabel,
    );
    this.exportButton = h(
      "button",
      { type: "button", class: "button button--small", disabled: true, on: { click: () => this.exportCSV() } },
      "Export CSV",
    );
    const head = h(
      "div",
      { class: "page-head live-head" },
      h(
        "div",
        {},
        h("h1", {}, "Live data"),
        h(
          "p",
          { class: "page-head__lead" },
          this.statusEl,
          " · ",
          this.rateEl,
          " · plots grouped by unit",
          this.pausedEl,
        ),
      ),
      h(
        "div",
        { class: "live-toolbar" },
        h("div", { class: "button-group", role: "group", aria: { label: "Time window" } }, this.windowButtons),
        this.pauseButton,
        this.exportButton,
      ),
    );

    const alert = (kind, role) => {
      const text = h("span");
      const el = h("div", { class: `alert alert--${kind}`, role, hidden: true }, icon("warning"), text);
      return { el, text };
    };
    this.overflowAlert = alert("warning", "status");
    this.limitAlert = alert("warning", "status");
    this.configAlert = alert("warning", "status");
    this.errorAlert = alert("error", "alert");

    this.plotsEl = h("div", { class: "live-plots" });
    this.emptyEl = h("div", { class: "card live-empty" }, "Select one or more channels to plot them.");
    this.captionEl = h("caption", {});
    this.statsBody = h("tbody");
    const columns = ["Channel", "Last", "Mean", "Std dev", "Min", "Max", "Points"];
    const table = h(
      "table",
      { class: "table live-stats" },
      this.captionEl,
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          columns.map((column) => h("th", { scope: "col" }, column)),
        ),
      ),
      this.statsBody,
    );
    const main = h(
      "section",
      { class: "split__main live-main", aria: { label: "Plots" } },
      head,
      this.overflowAlert.el,
      this.limitAlert.el,
      this.configAlert.el,
      this.errorAlert.el,
      this.plotsEl,
      this.emptyEl,
      h("div", { class: "card card--flush" }, table),
    );
    this.unavailableText = h("span");
    this.unavailableEl = h(
      "div",
      { class: "card live-unavailable", hidden: true },
      h("h1", {}, "Live data"),
      h("p", { class: "alert alert--error", role: "alert" }, icon("cross"), this.unavailableText),
    );
    this.content = [aside, main];
    this.root.classList.add("live", "split");
    this.root.replaceChildren(this.unavailableEl, aside, main);
  }

  /**
   * Disable the page while the MQTT listener is not connected (`state`, e.g. "disconnected"); null enables it. Users
   * who are no admins get the `message` of the server for it.
   */
  setBrokerState(state, message = null) {
    this.brokerState = state;
    this.unavailableText.textContent = state
      ? `${message ?? `The MQTT broker is ${state}`}. The live data is shown again as soon as the broker is connected.`
      : "";
    this.unavailableEl.hidden = !state;
    for (const el of this.content) {
      el.hidden = Boolean(state);
    }
  }

  /**
   * Load the state of the MQTT listener. If it cannot be fetched (the server is unreachable, which the header reports),
   * the page stays as it is until the socket pushes the state.
   */
  async checkBroker() {
    let status;
    try {
      status = await getJSON(this.urls.status, { fetchFn: this.deps.fetchFn });
    } catch {
      return;
    }
    await this.onBrokerStatus(status);
  }

  /**
   * Apply a state of the MQTT listener (the status document of the API). Starts the page the first time it is
   * connected.
   */
  async onBrokerStatus(status) {
    this.setBrokerState(status.connected ? null : status.state, status.message);
    if (status.connected && !this.started) {
      await this.begin();
    }
  }

  /** Subscribe to a stream of the socket of the page, if there is one. */
  subscribe(stream, onUpdate) {
    if (this.deps.socket) {
      this.subscriptions.push(this.deps.socket.subscribe(stream, onUpdate));
    }
  }

  showAlert(alert, message) {
    alert.text.textContent = message;
    alert.el.hidden = !message;
  }

  setStatus(state) {
    const [text, modifier] = STATUS[state];
    this.status = state;
    this.statusEl.textContent = text;
    this.statusEl.classList.toggle("status-dot--ok", modifier === "status-dot--ok");
    this.statusEl.classList.toggle("status-dot--error", modifier === "status-dot--error");
  }

  // ---- Loading ----

  /**
   * Start the page. With a status URL the data is only loaded once the MQTT listener is connected: without the broker
   * there is no live data, and the page shows that instead of empty plots and errors.
   */
  async start() {
    if (!this.urls.status) {
      return this.begin();
    }
    for (const el of this.content) {
      el.hidden = true; // until the first check: no flash of an empty page
    }
    await this.checkBroker();
    this.subscribe("status", (status) => this.onBrokerStatus(status));
  }

  async begin() {
    this.started = true;
    this.watchSocket();
    const [channels, graph] = await Promise.all([
      this.load(this.urls.channels, this.errorAlert, "Could not load the channels:"),
      this.load(
        this.urls.graph,
        this.configAlert,
        "Channels are not grouped by sensor, the configuration could not be loaded:",
      ),
    ]);
    if (this.unauthorized) {
      return;
    }
    this.index = indexGraph(graph);
    this.updateMeta(channels ?? []);
    this.rebuildSidebar();
    // Only the channels of the URL (?topic=): none are picked by default
    this.setSelection(readSelectedTopics(this.deps.doc));
    this.applyFilter(); // the plotted channels are shown even if a filter hides them
    this.subscribe("channels", (channels) => this.onChannels(channels));
    // a plain call: setInterval throws "Illegal invocation" as a method of deps
    const { setIntervalFn, win } = this.deps;
    this.timers.push(setIntervalFn(() => this.tick(), TICK_INTERVAL));
    win.addEventListener("resize", this.onResize);
    this.deps.doc.addEventListener("keydown", this.onKeydown);
    this.subscriptions.push(findInSearchField(this.filterInput, this.deps.doc));
  }

  /** GET JSON. Errors are shown in the alert (401 shows the "session expired" notice) and give null. */
  async load(url, alert, message) {
    try {
      const data = await getJSON(url, { fetchFn: this.deps.fetchFn });
      this.showAlert(alert, "");
      return data;
    } catch (error) {
      if (error.status === 401) {
        if (!this.unauthorized) {
          this.unauthorized = true;
          this.deps.onUnauthorized();
        }
      } else {
        // The details of a rejected request tell what is wrong with it, e.g. which topic filter is invalid. Those of a
        // server error, e.g. an unreachable database, are too technical for the alert.
        const details =
          error.status < 500 && typeof error.details === "string" && error.details ? ` ${error.details}` : "";
        this.showAlert(alert, `${message} ${error.message}${details}`);
      }
      return null;
    }
  }

  ensureMeta(topic) {
    if (!this.meta.has(topic)) {
      this.meta.set(topic, { uuid: null, unit: null, value: null, timestamp: null, rate: null });
    }
    return this.meta.get(topic);
  }

  /** Store the channel list of the API. Returns true if there are new topics. */
  updateMeta(channels) {
    let added = false;
    for (const channel of channels) {
      added ||= !this.rows.has(channel.topic);
      this.meta.set(channel.topic, {
        uuid: channel.uuid,
        unit: channel.unit,
        value: channel.value,
        timestamp: channel.timestamp,
        rate: channel.rate,
      });
    }
    return added;
  }

  /**
   * Apply the channel list pushed by the server: new topics appear in the sidebar, the values and rates are updated.
   */
  onChannels(channels) {
    this.showAlert(this.errorAlert, "");
    if (this.updateMeta(channels)) {
      this.rebuildSidebar();
    }
    this.updateRate();
    this.schedule();
  }

  async backfill() {
    const fresh = [];
    const known = [];
    let since = Infinity;
    for (const topic of this.selected) {
      const newest = this.buffers.get(topic).newest;
      if (newest === null) {
        fresh.push(topic);
      } else {
        known.push(topic);
        since = Math.min(since, newest);
      }
    }
    const requests = [];
    if (fresh.length) {
      requests.push(this.loadHistory(fresh, null));
    }
    if (known.length) {
      requests.push(this.loadHistory(known, since));
    }
    await Promise.all(requests);
  }

  async loadHistory(topics, since) {
    const data = await this.load(
      `${this.urls.history}?${topicQuery(topics, since)}`,
      this.errorAlert,
      "Could not load the history:",
    );
    for (const item of data ?? []) {
      const buffer = this.buffers.get(item.topic);
      if (buffer) {
        buffer.merge(item.timestamps, item.values, item.sids);
        const meta = this.ensureMeta(item.topic);
        meta.unit ??= item.unit;
      }
    }
    for (const topic of topics) {
      if (this.buffers.has(topic)) {
        this.backfilled.add(topic);
      }
    }
    this.requestRender();
  }

  // ---- Stream ----

  openStream() {
    this.stopStream?.();
    this.stopStream = null;
    if (!this.selected.length) {
      this.setStatus("idle");
      return;
    }
    const { socket } = this.deps;
    if (!socket) {
      this.setStatus("closed");
      return;
    }
    this.stopStream = socket.listen("data", (event, data) => this.onEvent(event, data), { topics: this.selected });
    this.setStatus(socket.state === "open" ? "connected" : "connecting");
  }

  /** Follow the connection of the socket of the page; the stream "data" is subscribed again after a reconnect. */
  watchSocket() {
    if (this.deps.socket) {
      this.subscriptions.push(this.deps.socket.onState((state) => this.onSocketState(state)));
    }
  }

  onSocketState(state) {
    if (state === "open") {
      this.deps.report("ok");
      if (this.hadError) {
        this.hadError = false;
        this.backfill(); // fill the gap while the stream was down
      }
    } else {
      this.hadError = true;
      this.deps.report("lost"); // the header checks whether the server is down or the session expired
    }
    if (this.selected.length) {
      this.setStatus({ open: "connected", lost: "reconnecting" }[state] ?? "closed");
    }
  }

  onEvent(event, data) {
    if (event === "data") {
      this.onData(data);
    } else if (event === "overflow") {
      this.onOverflow(data);
    }
  }

  onData(points) {
    for (const point of points) {
      const buffer = this.buffers.get(point.topic);
      if (buffer) {
        buffer.push(point.sid ?? 0, point.timestamp, point.value);
        const meta = this.ensureMeta(point.topic);
        meta.unit ??= point.unit;
      }
    }
    this.requestRender();
  }

  onOverflow(data) {
    this.dropped += data.dropped;
    const message = `${formatCount(this.dropped)} points dropped, the browser is too slow.`;
    this.showAlert(this.overflowAlert, this.dropped > 0 ? message : "");
    this.backfill(); // the dropped points may still be in the server's history
  }

  // ---- Sidebar and selection ----

  isEnabled(topic) {
    return this.index.get(topic)?.enabled ?? true;
  }

  unitOf(topic) {
    return this.meta.get(topic)?.unit ?? null;
  }

  /** The newest known point of a topic {timestamp, value}: from the buffer or the channels API. */
  latest(topic) {
    const buffered = this.buffers.get(topic)?.last() ?? null;
    const meta = this.meta.get(topic);
    const timestamp = meta?.timestamp ?? null;
    if (buffered && (timestamp === null || buffered.timestamp >= timestamp)) {
      return buffered;
    }
    return timestamp === null ? null : { timestamp, value: meta.value };
  }

  rebuildSidebar() {
    const topics = [...this.index.keys(), ...this.meta.keys(), ...this.selected];
    this.groups = groupTopics(topics, this.index);
    this.rows.clear();
    this.groupEls = this.groups.map((group, i) => {
      const id = `live-group-${i}`;
      const rows = group.topics.map((topic) => this.buildRow(topic, group.label));
      const channels = h("div", { class: "live-group__channels", id: `${id}-channels` }, rows);
      const count = h("span", { class: "live-group__count" });
      const toggle = h(
        "button",
        {
          type: "button",
          class: "live-group__toggle",
          aria: { controls: channels.id },
          on: { click: () => this.toggleGroup(group.label) },
        },
        icon("chevron-down"), // turned to the right while the group is folded
        h("span", { class: "live-group__label", id }, group.label),
        count,
      );
      const el = h("div", { class: "live-group", role: "group", aria: { labelledby: id } }, toggle, channels);
      return { el, group, toggle, channels, count };
    });
    this.groupsEl.replaceChildren(...this.groupEls.map((entry) => entry.el));
    this.applyFilter();
    this.updateCount();
  }

  buildRow(topic, group) {
    const enabled = this.isEnabled(topic);
    const checkbox = h("input", { type: "checkbox", on: { change: () => this.toggle(topic, checkbox.checked) } });
    const marker = enabled
      ? h("span", { class: "live-swatch", aria: { hidden: "true" } })
      : h(
          "span",
          { class: "state-icon state-icon--disabled live-channel__state", title: "Sensor disabled" },
          icon("cross", { label: "Sensor disabled" }),
        );
    const value = h("span", { class: "live-channel__value" });
    const label = h(
      "label",
      { class: ["live-channel", !enabled && "is-disabled"] },
      checkbox,
      marker,
      h("span", { class: "live-channel__topic" }, topic),
      value,
    );
    this.rows.set(topic, { label, checkbox, swatch: enabled ? marker : null, value, group });
    this.updateRow(topic);
    return label;
  }

  updateRow(topic) {
    const row = this.rows.get(topic);
    const point = this.latest(topic);
    const colour = this.colours.get(topic) ?? "";
    row.checkbox.checked = this.colours.has(topic);
    row.value.textContent = point ? formatEngineering(point.value, this.unitOf(topic) ?? "") : "no data";
    row.value.classList.toggle("live-channel__value--empty", !point);
    row.label.title = `Rate: ${formatRate(this.meta.get(topic)?.rate)} · Last: ${formatTime(point?.timestamp)}`;
    if (row.swatch) {
      row.swatch.style.background = colour;
      row.swatch.classList.toggle("live-swatch--on", Boolean(colour));
    }
  }

  /** Show the channels that match the filter text and the filters; a plotted channel is never hidden by a filter. */
  applyFilter() {
    const text = this.filterInput.value;
    const hidden = (topic) => this.filters.hideDisabled && !this.isEnabled(topic) && !this.selected.includes(topic);
    if (!text.trim()) {
      this.foldedWhileFiltering = null;
    } else {
      this.foldedWhileFiltering ??= new Set();
    }
    const foldedGroups = this.foldedGroups();
    let matched = 0;
    for (const { el, group, toggle, channels } of this.groupEls) {
      let visible = 0;
      for (const topic of group.topics) {
        // The sensor of the last message too: it may be missing in the configuration
        const uuids = [...(this.index.get(topic)?.uuids ?? []), this.meta.get(topic)?.uuid];
        const show = matchesFilter(topic, group.label, text, uuids) && !hidden(topic);
        this.rows.get(topic).label.hidden = !show;
        visible += show ? 1 : 0;
      }
      el.hidden = visible === 0;
      matched += visible;
      const folded = foldedGroups.has(group.label);
      channels.hidden = folded;
      el.classList.toggle("is-folded", folded);
      toggle.setAttribute("aria-expanded", String(!folded));
      toggle.title = folded ? "Show the channels" : "Hide the channels";
    }
    // Like the search of the topology and the configuration lists: say why the list is empty
    this.noMatchEl.hidden = matched > 0 || !text.trim();
    this.noMatchEl.textContent = this.noMatchEl.hidden ? "" : `Nothing matches “${text.trim()}”.`;
    this.updateGroupCounts();
  }

  /**
   * Show how many channels of each group are shown, so that a folded group still tells. The number is red, if a channel
   * of the group is plotted.
   */
  updateGroupCounts() {
    for (const { group, count } of this.groupEls) {
      count.textContent = String(group.topics.filter((topic) => !this.rows.get(topic).label.hidden).length);
      count.classList.toggle(
        "live-group__count--plotted",
        group.topics.some((topic) => this.colours.has(topic)),
      );
    }
  }

  /** The labels of the groups folded now: while a filter text is typed, those folded since. */
  foldedGroups() {
    return this.foldedWhileFiltering ?? this.folded;
  }

  /** Fold or unfold a group of the sidebar. */
  toggleGroup(label) {
    const folded = this.foldedGroups();
    if (!folded.delete(label)) {
      folded.add(label);
    }
    this.applyFilter();
  }

  updateCount() {
    this.countEl.textContent = `${this.rows.size} known · ${this.selected.length} plotted`;
  }

  updateRate() {
    const total = this.selected.reduce((sum, topic) => sum + (this.meta.get(topic)?.rate ?? 0), 0);
    this.rateEl.textContent = formatRate(total);
  }

  toggle(topic, on) {
    if (on && this.selected.length >= MAX_PLOTTED) {
      this.showAlert(
        this.limitAlert,
        `At most ${MAX_PLOTTED} channels can be plotted at once. Deselect a channel first.`,
      );
      this.updateRow(topic); // Untick it again
      return;
    }
    this.setSelection(on ? [...this.selected, topic] : this.selected.filter((t) => t !== topic));
  }

  setSelection(topics) {
    // More channels would overwhelm the browser, e.g. all the channels of a Kraken node linked from an old bookmark
    const unique = [...new Set(topics)];
    const next = unique.slice(0, MAX_PLOTTED);
    this.showAlert(
      this.limitAlert,
      unique.length > next.length
        ? `Plotting the first ${MAX_PLOTTED} of ${unique.length} channels. ` +
            `At most ${MAX_PLOTTED} channels can be plotted at once.`
        : "",
    );
    for (const topic of this.selected) {
      if (!next.includes(topic)) {
        this.buffers.delete(topic);
        this.backfilled.delete(topic);
        this.colours.delete(topic);
        this.sidColours.delete(topic);
      }
    }
    for (const topic of next) {
      if (!this.buffers.has(topic)) {
        this.buffers.set(topic, new TopicBuffer(this.deps.capacity));
        this.colours.set(topic, nextColour([...this.colours.values(), ...this.extraColours()]));
      }
    }
    this.selected = next;
    if (next.some((topic) => !this.rows.has(topic))) {
      this.rebuildSidebar();
    }
    replaceQuery({ topic: next }, this.deps.win);
    this.dropped = 0;
    this.showAlert(this.overflowAlert, "");
    this.exportButton.disabled = !next.length;
    this.updateCount();
    this.updateGroupCounts();
    this.updateRate();
    this.openStream();
    this.backfill();
    this.requestRender(true);
  }

  // ---- Controls ----

  setFilter(name, checked) {
    this.filters[name] = checked;
    this.filterMenu.showCount(this.filters);
    replaceQuery({ [name]: checked === DEFAULT_FILTERS[name] ? null : String(Number(checked)) }, this.deps.win);
    this.applyFilter();
  }

  setWindow(seconds) {
    this.windowSeconds = seconds;
    replaceQuery({ window: seconds === DEFAULT_WINDOW ? null : String(seconds) }, this.deps.win);
    WINDOWS.forEach((option, i) =>
      this.windowButtons[i].setAttribute("aria-pressed", String(option.seconds === seconds)),
    );
    this.requestRender(true);
  }

  togglePause() {
    this.paused = !this.paused;
    this.frozenEnd = this.paused ? this.clock() : null;
    this.pauseButton.setAttribute("aria-pressed", String(this.paused));
    this.pauseButton.firstChild.replaceWith(pauseIcon(this.paused));
    this.pauseLabel.textContent = this.paused ? "Resume" : "Pause";
    this.pausedEl.hidden = !this.paused;
    this.requestRender(true);
  }

  /** The current time on the server clock in seconds: the clock of the browser plus the offset of the socket. */
  clock() {
    return this.deps.now() / 1000 + (this.deps.socket?.clockOffset ?? 0);
  }

  /** The visible window {start, end}, frozen while paused. */
  view() {
    const end = this.paused ? this.frozenEnd : this.clock();
    return { start: end - this.windowSeconds, end };
  }

  /** The colours of the further SIDs of all topics. */
  extraColours() {
    return [...this.sidColours.values()].flatMap((colours) => [...colours.values()]);
  }

  /**
   * The plot lines of a topic: one per SID, or one for a topic without points. [{key, topic, sid, label, colour}]
   * A topic with a single SID has the key and the label of the topic. A topic with several SIDs (a sensor that
   * publishes several readings to one topic) has lines labelled "<topic> · sid <n>": the first SID has the colour of
   * the topic, the others get the next free colours.
   */
  linesOf(topic) {
    const sids = this.buffers.get(topic).sids;
    if (sids.length < 2) {
      return [{ key: topic, topic, sid: sids[0] ?? null, label: topic, colour: this.colours.get(topic) }];
    }
    if (!this.sidColours.has(topic)) {
      this.sidColours.set(topic, new Map());
    }
    const extra = this.sidColours.get(topic);
    return sids.map((sid, i) => {
      if (i > 0 && !extra.has(sid)) {
        extra.set(sid, nextColour([...this.colours.values(), ...this.extraColours()]));
      }
      const colour = i ? extra.get(sid) : this.colours.get(topic);
      return { key: JSON.stringify([topic, sid]), topic, sid, label: `${topic} · sid ${sid}`, colour };
    });
  }

  /**
   * The visible points of the lines of the selected channels: [{key, topic, sid, label, colour, unit, timestamps,
   * values}].
   */
  visibleSeries({ start, end }) {
    return this.selected.flatMap((topic) =>
      this.linesOf(topic).map((line) => ({
        ...line,
        unit: this.unitOf(topic),
        ...this.buffers.get(topic).range(line.sid, start, end),
      })),
    );
  }

  /**
   * The sentences of the warning sign of a chart: one per channel of `group` with values that are not plotted, e.g.
   * "lab1/humidity (Humidity bricklet): timestamps 42 s ahead of the server clock". These are the channels without a
   * point in the window, and those whose newest values are ahead of it. A channel whose history is still loading is
   * left out.
   */
  unplotted(group) {
    const clock = this.clock();
    return group.topics.flatMap((topic) => {
      const newest = this.latest(topic)?.timestamp ?? null;
      if (newest === null && !this.backfilled.has(topic)) {
        return [];
      }
      const plotted = group.lines.some((line) => line.topic === topic && line.timestamps.length);
      const reason = unplottedReason(newest, plotted ? -Infinity : this.viewRange.start, clock);
      const sensor = this.index.get(topic)?.group ?? NOT_IN_CONFIG;
      return reason ? [`${topic}${sensor === NOT_IN_CONFIG ? "" : ` (${sensor})`}: ${reason}`] : [];
    });
  }

  exportCSV() {
    const { BlobClass, urlApi, doc, setTimeoutFn, now } = this.deps;
    const series = this.visibleSeries(this.view()).map((item) => ({ ...item, unit: item.unit ?? "" }));
    const url = urlApi.createObjectURL(new BlobClass([toCSV(series)], { type: "text/csv;charset=utf-8" }));
    const link = h("a", { href: url, download: csvFilename(new Date(now())), class: "visually-hidden" });
    doc.body.append(link);
    link.click();
    link.remove();
    setTimeoutFn(() => urlApi.revokeObjectURL(url), 1000);
  }

  tick() {
    const cutoff = (this.paused ? this.frozenEnd : this.clock()) - MAX_AGE;
    for (const buffer of this.buffers.values()) {
      buffer.dropBefore(cutoff);
    }
    this.requestRender();
  }

  // ---- Rendering ----

  /** Request a redraw in the next animation frame. While paused the plots are only redrawn if forced. */
  requestRender(force = false) {
    this.pendingPlots ||= force || !this.paused;
    this.schedule();
  }

  schedule() {
    if (this.frame === null) {
      this.frame = this.deps.requestFrame(() => this.renderFrame());
    }
  }

  renderFrame() {
    this.frame = null;
    for (const topic of this.rows.keys()) {
      this.updateRow(topic);
    }
    if (this.pendingPlots) {
      this.pendingPlots = false;
      this.renderPlots();
    }
    if (this.pendingResize) {
      this.pendingResize = false;
      for (const { chart } of this.charts.values()) {
        chart.setSize({ width: this.plotWidth(), height: CHART_HEIGHT });
      }
    }
  }

  plotWidth() {
    return Math.max(300, this.plotsEl.clientWidth - 34);
  }

  renderPlots() {
    this.viewRange = this.view();
    const series = this.visibleSeries(this.viewRange);
    const groups = groupCharts(this.selected, (topic) => this.unitOf(topic)).map((group) => {
      const lines = series.filter((line) => group.topics.includes(line.topic));
      // A new SID changes the key: the chart is created again with a line for it.
      return { ...group, lines, key: JSON.stringify([group.units, lines.map((line) => [line.key, line.colour])]) };
    });
    // First, so that the tooltips of the charts get the precision of the new window
    this.renderStats(series);
    const keys = new Set(groups.map((group) => group.key));
    for (const [key, entry] of this.charts) {
      if (!keys.has(key)) {
        entry.chart.destroy();
        entry.card.remove();
        this.charts.delete(key);
      }
    }
    groups.forEach((group, i) => {
      const data = joinSeries(group.lines);
      let entry = this.charts.get(group.key);
      if (entry) {
        entry.chart.setData(data);
      } else {
        entry = this.createChart(group, data);
        this.charts.set(group.key, entry);
      }
      // The chart keeps its axes and legend; an overlay says that nothing of it falls into the window.
      entry.overlay.hidden = group.lines.some((line) => line.timestamps.length > 0);
      entry.warning.show(this.unplotted(group));
      if (this.plotsEl.children[i] !== entry.card) {
        this.plotsEl.insertBefore(entry.card, this.plotsEl.children[i]); // new charts are appended first
      }
    });
    this.emptyEl.hidden = this.selected.length > 0;
  }

  createChart(group, data) {
    const note = h("span", { class: "live-chart__note" }, "auto-scale");
    const title = group.units.map((unit, i) => [
      i ? " & " : "",
      unitLabel(unit),
      group.units.length > 1 ? h("span", { class: "live-chart__axis" }, i ? " (right axis)" : " (left axis)") : null,
    ]);
    const plot = h("div", {
      class: "live-chart__plot",
      role: "img",
      aria: {
        label:
          `Plot of ${group.lines.map((line) => line.label).join(", ")}. ` +
          "The statistics table below summarises the visible values.",
      },
    });
    const overlay = h(
      "div",
      { class: "live-chart__nodata", style: { height: `${CHART_HEIGHT}px` }, hidden: true },
      NO_DATA_TEXT,
    );
    const warning = plotWarning();
    const card = h(
      "div",
      { class: "card live-chart" },
      h(
        "div",
        { class: "live-chart__head" },
        h("span", { class: "live-chart__title" }, title),
        h("div", { class: "live-chart__notes" }, warning.el, note),
      ),
      h("div", { class: "live-chart__body" }, plot, overlay),
    );
    this.plotsEl.append(card);
    const chart = new this.deps.uPlot(this.chartOptions(group), data, plot);
    return { card, chart, overlay, warning };
  }

  chartOptions(group) {
    const axisStyle = { stroke: THEME.axis, font: THEME.font, ticks: { stroke: THEME.tick, width: 1, size: 4 } };
    const valueAxis = (_unit, i) => ({
      ...axisStyle,
      scale: `y${i}`,
      side: i ? 1 : 3,
      grid: { show: i === 0, stroke: THEME.grid, width: 1 },
      size: (u, values) => axisSize(values),
      values: (u, splits) => tickLabels(splits),
    });
    return {
      width: this.plotWidth(),
      height: CHART_HEIGHT,
      scales: Object.fromEntries([
        ["x", { time: true, range: () => [this.viewRange.start, this.viewRange.end] }],
        ...group.units.map((unit, i) => [`y${i}`, { auto: true }]),
      ]),
      series: [
        { label: "Time" },
        ...group.lines.map((line) => ({
          label: line.label,
          scale: `y${group.units.indexOf(line.unit)}`,
          stroke: line.colour,
          width: 1.6,
          spanGaps: false,
        })),
      ],
      axes: [
        { ...axisStyle, grid: { stroke: THEME.grid, width: 1 }, values: (u, splits) => timeTickLabels(splits) },
        ...group.units.map(valueAxis),
      ],
      // A click on a name shows only that line, or all lines again if it is the only one shown; Ctrl+click (Cmd+click)
      // hides or shows just that line.
      cursor: { drag: { x: false, y: false } },
      legend: { show: true, live: false, isolate: true },
      plugins: [
        tooltipPlugin({
          time: formatTime,
          lines: group.lines.map((line) => ({
            label: line.label,
            colour: line.colour,
            // With the decimals of the statistics row of the line, see renderStats()
            format: (value) => formatLegend(value, line.unit ?? "", this.precision.get(line.key)),
          })),
        }),
      ],
    };
  }

  renderStats(series) {
    const label = WINDOWS.find((option) => option.seconds === this.windowSeconds).label;
    this.captionEl.textContent = `Statistics over the ${label} window${this.paused ? " (paused)" : ""}`;
    this.precision.clear();
    const rows = series.map(({ key, label: name, unit, colour, values }) => {
      const stats = computeStats(values);
      const exponent = statExponent(stats);
      this.precision.set(key, { std: stats.std, exponent });
      const swatch = h("span", {
        class: "live-swatch live-swatch--on",
        aria: { hidden: "true" },
        style: { background: colour },
      });
      const cells = stats.points
        ? [
            h("td", { dataset: { label: "Last" } }, formatStat(stats.last, stats.std, exponent)),
            h("td", { dataset: { label: "Mean" } }, formatStat(stats.mean, stats.std, exponent)),
            h("td", { dataset: { label: "Std dev" } }, formatStd(stats.std)),
            h("td", { dataset: { label: "Min" } }, formatStat(stats.min, stats.std, exponent)),
            h("td", { dataset: { label: "Max" } }, formatStat(stats.max, stats.std, exponent)),
          ]
        : [h("td", { colspan: "5", class: "live-stats__nodata" }, "no data")];
      return h(
        "tr",
        {},
        h(
          "th",
          { scope: "row" },
          swatch,
          breakableTopic(name),
          unit ? h("span", { class: "live-stats__unit" }, ` ${unit}`) : null,
        ),
        cells,
        h("td", { dataset: { label: "Points" } }, formatCount(stats.points)),
      );
    });
    if (!rows.length) {
      rows.push(h("tr", {}, h("td", { colspan: "7", class: "live-stats__empty" }, "No channels selected.")));
    }
    this.statsBody.replaceChildren(...rows);
  }

  destroy() {
    this.stopStream?.();
    this.stopStream = null;
    for (const unsubscribe of this.subscriptions.splice(0)) {
      unsubscribe();
    }
    for (const timer of this.timers) {
      this.deps.clearIntervalFn(timer);
    }
    for (const { chart } of this.charts.values()) {
      chart.destroy();
    }
    this.charts.clear();
    this.deps.win.removeEventListener("resize", this.onResize);
    this.filterMenu.stop();
    this.deps.doc.removeEventListener("keydown", this.onKeydown);
  }
}

/** Mount the page. All browser APIs can be injected for the tests; `uPlot` (the constructor) is required. */
export function mount(root, deps = {}) {
  const win = deps.win ?? globalThis.window;
  const doc = deps.doc ?? globalThis.document;
  const page = new LivePage(root, {
    fetchFn: globalThis.fetch,
    socket: sharedSocket(doc),
    setIntervalFn: globalThis.setInterval,
    clearIntervalFn: globalThis.clearInterval,
    setTimeoutFn: globalThis.setTimeout,
    requestFrame: (fn) => globalThis.requestAnimationFrame(fn),
    now: () => Date.now(),
    BlobClass: globalThis.Blob,
    urlApi: globalThis.URL,
    report: (state) => reportConnection(state, doc),
    onUnauthorized: () => reportConnection("expired", doc),
    capacity: DEFAULT_CAPACITY,
    ...deps,
    win,
    doc,
  });
  page.ready = page.start();
  return page;
}

export async function autoMount(doc = globalThis.document, loader = loadUPlot) {
  const root = doc?.getElementById("live");
  if (!root) {
    return null;
  }
  return mount(root, { uPlot: await loader() });
}

autoMount();
