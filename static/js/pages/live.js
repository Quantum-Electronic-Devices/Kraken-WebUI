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
 * not at the newest timestamp: a sensor with a wrong clock must not move the window of the other channels.
 *
 * This module loads the data and connects the parts of the page: the data of the channels (live/store.js), the sidebar
 * (live/sidebar.js), the head with the buttons (live/toolbar.js), the charts (live/charts.js) and the statistics table
 * (live/stats_table.js).
 *
 * The state of the MQTT listener and the channel list (latest values and rates of the sidebar) are loaded once and
 * then pushed by the server over the WebSocket of the page (lib/socket.js) whenever they change.
 */

import { getJSON } from "../lib/api.js";
import { reportConnection } from "../lib/connection.js";
import { alertBox, h, icon, setAlert } from "../lib/dom.js";
import { findInSearchField, replaceQuery } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { DEFAULT_CAPACITY } from "../live/buffer.js";
import { MAX_PLOTTED, indexGraph } from "../live/channels.js";
import { Charts } from "../live/charts.js";
import { csvFilename, toCSV } from "../live/csv.js";
import { DEFAULT_WINDOW, WINDOWS, readSelectedTopics, readWindow, topicQuery } from "../live/options.js";
import { Sidebar } from "../live/sidebar.js";
import { formatCount } from "../live/stats.js";
import { StatsTable } from "../live/stats_table.js";
import { ChannelStore } from "../live/store.js";
import { Toolbar } from "../live/toolbar.js";

/** Points older than the largest window are dropped from the buffers. */
export const MAX_AGE = 3600;
/** How often old points are dropped and the plots move on (ms); nothing is requested. */
export const TICK_INTERVAL = 1000;

/** Load the vendored uPlot (not imported statically: it needs a browser with devicePixelRatio). */
export async function loadUPlot() {
  return (await import("../../vendor/uplot/uPlot.esm.js")).default;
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
    this.store = new ChannelStore(deps.capacity);
    this.windowSeconds = readWindow(deps.win.location.search); // kept in the URL, so it survives a reload
    this.paused = false;
    this.frozenEnd = null;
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
    this.onKeydown = (event) => event.key === "Escape" && this.sidebar.filterMenu.close();
    this.onResize = () => {
      this.pendingResize = true;
      this.schedule();
    };
    this.build();
  }

  // ---- DOM ----

  build() {
    this.sidebar = new Sidebar(this.store, {
      doc: this.deps.doc,
      win: this.deps.win,
      onToggle: (topic, on) => this.toggle(topic, on),
    });
    this.toolbar = new Toolbar(this.windowSeconds, {
      onWindow: (seconds) => this.setWindow(seconds),
      onPause: () => this.togglePause(),
      onExport: () => this.exportCSV(),
    });
    this.stats = new StatsTable();
    this.charts = new Charts(this.store, this.deps.uPlot, this.stats.precision);

    const alert = (kind, role) => alertBox(kind, "warning", null, { role, hidden: true });
    this.overflowAlert = alert("warning", "status");
    this.limitAlert = alert("warning", "status");
    this.configAlert = alert("warning", "status");
    this.errorAlert = alert("error", "alert");

    this.emptyEl = h("div", { class: "card live-empty" }, "Select one or more channels to plot them.");
    const main = h(
      "section",
      { class: "split__main live-main", aria: { label: "Plots" } },
      this.toolbar.el,
      this.overflowAlert,
      this.limitAlert,
      this.configAlert,
      this.errorAlert,
      this.charts.el,
      this.emptyEl,
      h("div", { class: "card card--flush" }, this.stats.el),
    );
    this.unavailableText = h("span");
    this.unavailableEl = h(
      "div",
      { class: "card live-unavailable", hidden: true },
      h("h1", {}, "Live data"),
      h("p", { class: "alert alert--error", role: "alert" }, icon("cross"), this.unavailableText),
    );
    this.content = [this.sidebar.el, main];
    this.root.classList.add("live", "split");
    this.root.replaceChildren(this.unavailableEl, ...this.content);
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
    setAlert(alert, message || null);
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
    this.store.index = indexGraph(graph);
    this.store.updateMeta(channels ?? []);
    this.sidebar.rebuild();
    // Only the channels of the URL (?topic=): none are picked by default
    this.setSelection(readSelectedTopics(this.deps.doc));
    this.sidebar.applyFilter(); // the plotted channels are shown even if a filter hides them
    this.subscribe("channels", (channels) => this.onChannels(channels));
    // a plain call: setInterval throws "Illegal invocation" as a method of deps
    const { setIntervalFn, win } = this.deps;
    this.timers.push(setIntervalFn(() => this.tick(), TICK_INTERVAL));
    win.addEventListener("resize", this.onResize);
    this.deps.doc.addEventListener("keydown", this.onKeydown);
    this.subscriptions.push(findInSearchField(this.sidebar.filterInput, this.deps.doc));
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

  /**
   * Apply the channel list pushed by the server: new topics appear in the sidebar, the values and rates are updated.
   */
  onChannels(channels) {
    this.showAlert(this.errorAlert, "");
    const added = channels.some((channel) => !this.sidebar.has(channel.topic));
    this.store.updateMeta(channels);
    if (added) {
      this.sidebar.rebuild();
    }
    this.toolbar.setRate(this.store.selectedRate());
    this.schedule();
  }

  async backfill() {
    const fresh = [];
    const known = [];
    let since = Infinity;
    for (const topic of this.store.selected) {
      const newest = this.store.buffers.get(topic).newest;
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
    this.store.addHistory(topics, data);
    this.requestRender();
  }

  // ---- Stream ----

  openStream() {
    this.stopStream?.();
    this.stopStream = null;
    if (!this.store.selected.length) {
      this.toolbar.setStatus("idle");
      return;
    }
    const { socket } = this.deps;
    if (!socket) {
      this.toolbar.setStatus("closed");
      return;
    }
    this.stopStream = socket.listen("data", (event, data) => this.onEvent(event, data), {
      topics: this.store.selected,
    });
    this.toolbar.setStatus(socket.state === "open" ? "connected" : "connecting");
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
    if (this.store.selected.length) {
      this.toolbar.setStatus({ open: "connected", lost: "reconnecting" }[state] ?? "closed");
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
    this.store.addPoints(points);
    this.requestRender();
  }

  onOverflow(data) {
    this.dropped += data.dropped;
    const message = `${formatCount(this.dropped)} points dropped, the browser is too slow.`;
    this.showAlert(this.overflowAlert, this.dropped > 0 ? message : "");
    this.backfill(); // the dropped points may still be in the server's history
  }

  // ---- Selection ----

  toggle(topic, on) {
    if (on && this.store.selected.length >= MAX_PLOTTED) {
      this.showAlert(
        this.limitAlert,
        `At most ${MAX_PLOTTED} channels can be plotted at once. Deselect a channel first.`,
      );
      this.sidebar.updateRow(topic); // Untick it again
      return;
    }
    const { selected } = this.store;
    this.setSelection(on ? [...selected, topic] : selected.filter((t) => t !== topic));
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
    this.store.select(next);
    if (next.some((topic) => !this.sidebar.has(topic))) {
      this.sidebar.rebuild();
    }
    replaceQuery({ topic: next }, this.deps.win);
    this.dropped = 0;
    this.showAlert(this.overflowAlert, "");
    this.toolbar.exportButton.disabled = !next.length;
    this.sidebar.updateCount();
    this.sidebar.updateGroupCounts();
    this.toolbar.setRate(this.store.selectedRate());
    this.openStream();
    this.backfill();
    this.requestRender(true);
  }

  // ---- Controls ----

  setWindow(seconds) {
    this.windowSeconds = seconds;
    replaceQuery({ window: seconds === DEFAULT_WINDOW ? null : String(seconds) }, this.deps.win);
    this.toolbar.setWindow(seconds);
    this.requestRender(true);
  }

  togglePause() {
    this.paused = !this.paused;
    this.frozenEnd = this.paused ? this.clock() : null;
    this.toolbar.setPaused(this.paused);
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

  exportCSV() {
    const { BlobClass, urlApi, doc, setTimeoutFn, now } = this.deps;
    const series = this.store.visibleSeries(this.view()).map((item) => ({ ...item, unit: item.unit ?? "" }));
    const url = urlApi.createObjectURL(new BlobClass([toCSV(series)], { type: "text/csv;charset=utf-8" }));
    const link = h("a", { href: url, download: csvFilename(new Date(now())), class: "visually-hidden" });
    doc.body.append(link);
    link.click();
    link.remove();
    setTimeoutFn(() => urlApi.revokeObjectURL(url), 1000);
  }

  tick() {
    this.store.dropBefore(this.view().end - MAX_AGE);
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
    this.sidebar.updateRows();
    if (this.pendingPlots) {
      this.pendingPlots = false;
      this.renderPlots();
    }
    if (this.pendingResize) {
      this.pendingResize = false;
      this.charts.resize();
    }
  }

  renderPlots() {
    const view = this.view();
    const series = this.store.visibleSeries(view);
    const { label } = WINDOWS.find((option) => option.seconds === this.windowSeconds);
    // First, so that the tooltips of the charts get the precision of the new window
    this.stats.render(series, `Statistics over the ${label} window${this.paused ? " (paused)" : ""}`);
    this.charts.render(series, view, this.clock());
    this.emptyEl.hidden = this.store.selected.length > 0;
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
    this.charts.destroy();
    this.deps.win.removeEventListener("resize", this.onResize);
    this.sidebar.filterMenu.stop();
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
