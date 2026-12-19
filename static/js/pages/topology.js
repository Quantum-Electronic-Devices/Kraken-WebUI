/**
 * The topology page: Kraken nodes -> hosts -> sensors -> channels, with live values and a detail panel.
 *
 * The mount element (#topology) carries the URLs in data-* attributes: graphUrl, channelsUrl, historyUrl, devicesUrl (the
 * devices the hosts of the Kraken nodes see: runtime-matched sensors are linked to these hosts only), liveUrl,
 * configUrl (the configuration pages), nodeLogsUrl (the logs of the Kraken node with the zero UUID; the page puts in the id
 * of the selected node), documentUrl (the configdb JSON API, used for the "Modified" date), schemaUrl (the schema of the
 * collections, for the names of the channels of the device types, see config/channels.js) and canEdit ("true" if the
 * user may create configs, e.g. for a device without one).
 *
 * The live values, the devices and the Kraken nodes, and the logs of the node in the panel are loaded once and then
 * pushed by the server over the WebSocket of the page (lib/socket.js) whenever they change. So are the changes of the
 * configuration database (config/stream.js): the graph is reloaded after changes.
 */

import { getJSON, loginRedirect } from "../lib/api.js";
import { connectionState, reportConnection } from "../lib/connection.js";
import { clear, closeButton, errorAlert, h, icon } from "../lib/dom.js";
import { RETRY_INTERVAL, isRetryable, unavailableMessage } from "../lib/retry.js";
import { formatDateTime } from "../lib/format.js";
import { findLiveLine, readLast, readStatus, showLive } from "../lib/live_line.js";
import { filterMenu } from "../lib/filter_menu.js";
import { findInSearchField, replaceQuery } from "../lib/page.js";
import { sharedSocket } from "../lib/socket.js";
import { ZERO_UUID, knownNodeIds, setKnownNodes } from "../config/nodes.js";
import { LIVE_HINT, debounce, openConfigStream } from "../config/stream.js";
import { layoutForest, treeParents } from "../topology/layout.js";
import {
  buildForest,
  filterGraph,
  lineage,
  isEmptyGraph,
  liveMap,
  neighbours,
  nodeCounts,
  prepareGraph,
  receivingCount,
  searchGraph,
  topicsOf,
} from "../topology/model.js";
import {
  channelValueText,
  channelValueTitle,
  isLiveEdge,
  LOG_LEVELS,
  onlineState,
  raiseLiveEdges,
  renderChannelValue,
  renderColumnLabels,
  renderEdges,
  renderLegend,
  renderLogs,
  renderNode,
  renderPanel,
  renderSparkline,
  showCount,
  statTile,
} from "../topology/render.js";

export { RETRY_INTERVAL, isRetryable };
/** The filters of the graph and their defaults: the options of the "Filters" dropdown, sorted by their labels. */
export const DEFAULT_FILTERS = Object.freeze({
  channels: true,
  hideDisabled: true,
  hideInactive: true,
  hideUnconfigured: true,
  unconfiguredOnly: false,
});
/** Filters that exclude each other: checking one unchecks the other. */
export const EXCLUSIVE_FILTERS = Object.freeze({
  unconfiguredOnly: "hideUnconfigured",
  hideUnconfigured: "unconfiguredOnly",
});
/**
 * The search text (?search=) and the filters (?<filter>=1 or 0) of the query string `search`. Missing and invalid values
 * give the defaults; of two filters that exclude each other, the one changed from its default wins.
 */
export function readView(search) {
  const params = new URLSearchParams(search);
  const view = { query: params.get("search") ?? "" };
  for (const [name, fallback] of Object.entries(DEFAULT_FILTERS)) {
    const value = params.get(name);
    view[name] = value === "1" ? true : value === "0" ? false : fallback;
  }
  for (const [name, other] of Object.entries(EXCLUSIVE_FILTERS)) {
    if (view[name] && !DEFAULT_FILTERS[name]) {
      view[other] = false;
    }
  }
  return view;
}

/** The query parameters of the search text and the filters for replaceQuery(); those with the default are removed. */
export function viewParams(state) {
  const params = { search: state.query || null };
  for (const [name, fallback] of Object.entries(DEFAULT_FILTERS)) {
    params[name] = state[name] === fallback ? null : state[name] ? "1" : "0";
  }
  return params;
}

/**
 * The time the pointer has to rest on a node (`on`), or off the nodes (`off`), before the highlighted lineage follows it
 * (ms). Leaving the nodes waits longer, so that crossing the gap between two nodes does not fade the graph back.
 */
export const HOVER_DELAY = Object.freeze({ on: 10, off: 250 });

/** The delay before the graph is reloaded after changes of the configuration database (ms). */
export const RELOAD_DELAY = 500;

/** A human-readable message for a failed graph request. */
export function graphErrorMessage(error) {
  return unavailableMessage(error, "topology") ?? `Could not load the topology: ${error.message}`;
}

function emptyState(urls) {
  return h(
    "div",
    { class: "card topo-empty" },
    h("h2", {}, "No hosts or sensors configured yet"),
    h(
      "p",
      { class: "muted" },
      "The topology is built from the configuration database. Add a sensor host first, then the sensors connected to it.",
    ),
    h("a", { class: "button button--primary", href: `${urls.configUrl}hosts/new/` }, "Add a host"),
  );
}

/**
 * Render the page into `root`, load the graph and the live values, then follow the updates of the live values, the
 * devices and the node logs pushed over `socket` (a LiveSocket, default: the socket of the page; null: no updates).
 *
 * `query` (default: location.search) may preselect a node with ?collection=<slug>&id=<document id>, and gives the search
 * text and the filters. Their changes replace the query string with `history` (see replaceQuery), so they survive a
 * reload.
 * `now` (ms) is the clock of the value tooltips ("Last value 3 h ago").
 * If the config database or the server is unavailable, the error is shown and the graph is loaded again every
 * RETRY_INTERVAL ms, as long as `root` is in the document.
 * Changes of the configuration database (over `socket`) reload the graph, debounced by RELOAD_DELAY ms.
 * Resolves to a controller {state, select(id), refresh(), stop(), reloadGraph()} once the graph is shown, or to null if there
 * is no graph to show.
 */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    socket = sharedSocket(),
    setTimeoutFn = globalThis.setTimeout,
    clearTimeoutFn = globalThis.clearTimeout,
    redirect = loginRedirect,
    report = reportConnection,
    location = globalThis.location,
    history = globalThis.history,
    query = location.search,
    now = () => Date.now(),
  } = {},
) {
  const urls = { ...root.dataset };
  const state = {
    prepared: null,
    stats: null,
    live: new Map(),
    byId: new Map(),
    selected: null,
    logs: null,
    logsKey: null,
    devices: [],
    deviceTypes: {},
    krakens: [],
    hosts: [],
    ...readView(query), // the search text (query) and the filters
    nodes: new Map(),
    edges: [],
    svg: null, // the edges layer
    hovered: null, // the node under the pointer or with the keyboard focus
    unwatchLogs: null,
  };

  const search = h("input", { class: "search-box__input", type: "search", placeholder: "Search label, topic, UID…" });
  search.value = state.query;
  // The filters are options of the "Filters" dropdown, the number of those that differ from the default on its button
  const keepView = () => replaceQuery(viewParams(state), { location, history });
  const filters = filterMenu(
    root.ownerDocument,
    [
      { name: "channels", label: "Channels", description: "Show the channels (MQTT topics) sensors publish to" },
      {
        name: "hideDisabled",
        label: "Hide disabled",
        description: "Hide disabled hosts, sensors and channels, and their entries",
      },
      {
        name: "hideInactive",
        label: "Hide inactive nodes",
        description: "Hide Kraken nodes that serve no enabled host and report no host at runtime",
      },
      { name: "hideUnconfigured", label: "Hide unconfigured", description: "Hide devices without a sensor config" },
      {
        name: "unconfiguredOnly",
        label: "Unconfigured only",
        description: "Show only discovered devices without a config",
      },
    ],
    DEFAULT_FILTERS,
    state,
    (name, checked) => {
      state[name] = checked;
      const other = EXCLUSIVE_FILTERS[name];
      if (other && checked) {
        state[other] = false;
        filters.setChecked(other, false);
      }
      filters.showCount(state);
      keepView();
      renderStage();
    },
  );
  const toolbar = h(
    "div",
    { class: "topo-toolbar" },
    h("label", { class: "search-box" }, icon("search"), h("span", { class: "visually-hidden" }, "Search"), search),
    filters.element,
  );
  const body = h("div", { class: "topo-body" });
  // The "Live" line of the configuration under the title, rendered by the server with the current state
  // (components/live_line.html), like on the configuration lists: the change stream keeps it up to date
  const liveEl = findLiveLine(root.ownerDocument);
  const liveLine = { status: readStatus(liveEl), last: readLast(liveEl) };
  const updateLiveLine = () => showLive(liveEl, liveLine.status, liveLine.last, LIVE_HINT);
  // Floats in the upper right corner of the graph while a node is selected.
  const panel = h("aside", {
    class: "card card--accent topo-panel",
    hidden: true,
    aria: { label: "Selected node", live: "polite" },
  });
  clear(root).append(
    h(
      "section",
      { class: "split__main" },
      h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Sensor topology"), liveEl), toolbar),
      body,
    ),
  );

  let graph;
  let alert = null;
  for (let attempt = 0; graph === undefined; attempt += 1) {
    try {
      graph = await getJSON(urls.graphUrl, { fetchFn });
    } catch (error) {
      const connection = connectionState(error);
      if (connection === "expired") {
        // On the first load, go to the login page; later the header asks to log in again.
        if (attempt === 0) {
          redirect();
        } else {
          report(connection);
        }
        return null;
      }
      report(connection);
      toolbar.hidden = true;
      const message = graphErrorMessage(error);
      if (alert?.textContent !== message) {
        const next = errorAlert(message);
        alert ? alert.replaceWith(next) : body.append(next);
        alert = next;
      }
      if (!isRetryable(error)) {
        return null;
      }
      await new Promise((resolve) => setTimeoutFn(resolve, RETRY_INTERVAL));
      if (!root.isConnected) {
        return null; // the page is gone
      }
    }
  }
  alert?.remove();
  toolbar.hidden = false;
  if (isEmptyGraph(graph)) {
    toolbar.hidden = true;
    body.append(emptyState(urls));
    return null;
  }

  // The devices the hosts see, the status of the Kraken nodes (their labels, hostnames, addresses and online state) and
  // whether they are connected to their hosts. If they cannot be loaded, no node is found: all are offline.
  const fetchDevices = () =>
    getJSON(urls.devicesUrl, { fetchFn }).then((data) => ({
      devices: data.devices,
      nodes: data.nodes,
      hosts: data.hosts ?? [],
    }));
  const current = () => ({ devices: state.devices, nodes: state.krakens, hosts: state.hosts });
  // The device types of the sensor collections name the channels of the devices that are online. Without them, the
  // sids are shown.
  const fetchDeviceTypes = async () => {
    const schema = urls.schemaUrl ? await getJSON(urls.schemaUrl, { fetchFn }) : { collections: [] };
    return Object.fromEntries(schema.collections.map((collection) => [collection.slug, collection.device_types]));
  };
  let devicesData;
  [devicesData, state.deviceTypes] = await Promise.all([
    fetchDevices().catch(current),
    fetchDeviceTypes().catch(() => ({})),
  ]);
  ({ devices: state.devices, nodes: state.krakens, hosts: state.hosts } = devicesData);
  const devicesKey = ({ devices, nodes, hosts }) =>
    JSON.stringify([
      devices.map((device) => [device.host_uuid, device.device_uuid, device.device_type ?? null]).sort(),
      nodes.map((node) => [node.node_id, node.online, node.label, node.hostname, node.address, node.version]),
      hosts.map((host) => [host.node_id, host.host_uuid, host.online]),
    ]);
  const prepare = () => {
    setKnownNodes(state.krakens);
    state.prepared = prepareGraph(graph, state.devices, knownNodeIds(), state.hosts, state.deviceTypes);
    state.stats = graph.stats;
    state.byId = new Map(state.prepared.nodes.map((node) => [node.id, node]));
  };
  prepare();
  let receiving;
  // The values of the tiles of the counted node kinds, set by renderStage(): the nodes drawn and hidden
  let counts;
  const renderStats = () => {
    receiving = h("div", { class: "stat__value" }, `0 / ${graph.stats.channels}`);
    const tiles = { kraken: "Kraken nodes", host: "Hosts", sensor: "Sensors", channel: "Channels" };
    const tileEls = Object.entries(tiles).map(([kind, label]) => [kind, statTile(label, "")]);
    counts = Object.fromEntries(tileEls.map(([kind, tile]) => [kind, tile.querySelector(".stat__value")]));
    return h(
      "div",
      { class: "stat-grid topo-stats" },
      ...tileEls.map(([, tile]) => tile),
      h("div", { class: "stat stat--accent" }, h("div", { class: "stat__label" }, "Receiving data"), receiving),
    );
  };
  let stats = renderStats();
  const stage = h("div", { class: "topo-stage" });
  const noMatch = h("p", { class: "topo-no-match muted", role: "status", hidden: true });
  body.append(
    stats,
    h("div", { class: "topo-graph" }, h("div", { class: "topo-canvas" }, noMatch, stage), panel),
    renderLegend(),
  );

  const applySelection = () => {
    for (const [id, el] of state.nodes) {
      el.classList.toggle("topo-node--selected", id === state.selected);
      el.setAttribute("aria-pressed", String(id === state.selected));
    }
    applyFocus();
  };

  /** Draw the live edges above the others and the highlighted edges (see applyFocus()) above all. */
  const raiseEdges = (svg) => {
    raiseLiveEdges(svg);
    svg.append(...svg.querySelectorAll(".topo-edge--focus"));
  };

  /**
   * Highlight the lineage (see lineage()) of the hovered node, else of the selected one, and fade everything else. The
   * highlighted edges are drawn on top.
   */
  const applyFocus = () => {
    const id = state.nodes.has(state.hovered) ? state.hovered : state.nodes.has(state.selected) ? state.selected : null;
    const focus =
      id === null
        ? null
        : lineage(
            id,
            state.edges.map(({ edge }) => edge),
          );
    for (const [nodeId, el] of state.nodes) {
      el.classList.toggle("topo-node--faded", focus !== null && !focus.nodes.has(nodeId));
    }
    const svg = stage.querySelector(".topo-edges");
    for (const { edge, el } of state.edges) {
      el.classList.toggle("topo-edge--focus", focus !== null && focus.edges.has(edge));
      el.classList.toggle("topo-edge--faded", focus !== null && !focus.edges.has(edge));
    }
    if (svg) {
      raiseEdges(svg);
    }
  };
  // The pointer has to rest on a node (or off the nodes) for HOVER_DELAY before the focus follows it, so that moving
  // across the graph does not flicker. The keyboard focus is followed at once.
  let hoverTimer = null;
  const cancelHover = () => {
    if (hoverTimer !== null) {
      clearTimeoutFn(hoverTimer);
      hoverTimer = null;
    }
  };
  const hover = (event) => {
    // Leaving a node for another one (or for a child element of the same node) is no change
    const leaving = event.type === "pointerout" || event.type === "focusout";
    const id = (leaving ? event.relatedTarget : event.target)?.closest?.(".topo-node")?.dataset.id ?? null;
    const follow = () => {
      hoverTimer = null;
      if (id !== state.hovered) {
        state.hovered = id;
        applyFocus();
      }
    };
    cancelHover();
    if (event.type.startsWith("focus")) {
      follow();
    } else {
      hoverTimer = setTimeoutFn(follow, id === null ? HOVER_DELAY.off : HOVER_DELAY.on);
    }
  };
  for (const type of ["pointerover", "pointerout", "focusin", "focusout"]) {
    stage.addEventListener(type, hover);
  }

  /** Dim the nodes shown only as the path to or the part below a hit of the search, and the edges not between hits. */
  const applySearch = (matched) => {
    for (const [id, el] of state.nodes) {
      el.classList.toggle("topo-node--dim", matched !== null && !matched.has(id));
    }
    for (const { edge, el } of state.edges) {
      el.classList.toggle(
        "topo-edge--dim",
        matched !== null && !(matched.has(edge.source) && matched.has(edge.target)),
      );
    }
  };

  const seconds = () => now() / 1000;

  const updateLive = () => {
    const time = seconds();
    receiving.textContent = `${receivingCount(state.prepared.nodes, state.live)} / ${graph.stats.channels}`;
    for (const [id, el] of state.nodes) {
      const node = state.byId.get(id);
      if (node.kind === "channel") {
        el.querySelector(".topo-node__value").replaceWith(renderChannelValue(node, state.live, time));
      }
    }
    for (const { edge, el } of state.edges) {
      el.classList.toggle("topo-edge--live", isLiveEdge(edge, state.byId, state.live));
    }
    raiseEdges(state.svg); // an edge that became live is moved up too, below the highlighted ones
    for (const el of panel.querySelectorAll("[data-value]")) {
      const channel = state.byId.get(`channel:${el.dataset.value}`);
      el.textContent = channelValueText(channel, state.live);
      const title = channelValueTitle(channel, state.live, time);
      if (title) {
        el.title = title;
      } else {
        el.removeAttribute("title");
      }
    }
  };

  /** Show the logs pushed for the Kraken node `node` (or nothing: null) in the logs section of the panel. */
  const watchLogs = (node) => {
    state.unwatchLogs?.();
    state.unwatchLogs = null;
    if (node && socket) {
      state.unwatchLogs = socket.subscribe(`logs:${node.data.node_id.toLowerCase()}`, (logs) => {
        const section = panel.querySelector(".topo-logs");
        if (section) {
          showLogsData(state.byId.get(state.logs), section, logs);
        }
      });
    }
  };

  const deselect = () => {
    state.selected = null;
    state.logs = null;
    watchLogs(null);
    applySelection();
    panel.hidden = true;
    panel.replaceChildren();
  };
  const onKeydown = (event) => {
    // Escape closes the dropdown first, then deselects the node
    if (event.key === "Escape" && !filters.close() && state.selected !== null) {
      deselect();
    }
  };
  root.ownerDocument.addEventListener("keydown", onKeydown);

  /** Show the logs of the Kraken node in the logs section. They are rendered again only if they changed, so that open tracebacks stay open. */
  const showLogsData = (node, section, logs) => {
    const online = onlineState(node);
    const key = JSON.stringify([LOG_LEVELS.map(([kind]) => logs[kind]), online]);
    if (key === state.logsKey || !panel.contains(section)) {
      return;
    }
    state.logsKey = key;
    section.replaceChildren(...renderLogs(logs, online).filter(Boolean));
  };

  /** Load the logs of the Kraken node. If they cannot be loaded, the logs shown are kept; without logs, the error is shown. */
  const loadLogs = async (node, section) => {
    let logs;
    try {
      logs = await getJSON(urls.nodeLogsUrl.replace(ZERO_UUID, node.data.node_id.toLowerCase()), { fetchFn });
    } catch (error) {
      if (state.logsKey === null && panel.contains(section)) {
        section.replaceChildren(errorAlert(`Could not load the logs: ${error.message}`));
      }
      return;
    }
    showLogsData(node, section, logs);
  };

  const setLogsButton = (button, open) => {
    button.textContent = open ? "Hide logs" : "Show logs";
    button.setAttribute("aria-expanded", String(open));
  };

  /** Show or hide the logs section of the panel; the logs are loaded when it is shown and follow the pushed changes. */
  const showLogs = (node, open) => {
    const section = panel.querySelector(".topo-logs");
    state.logs = open ? node.id : null;
    state.logsKey = null;
    setLogsButton(panel.querySelector("[data-logs]"), open);
    section.hidden = !open;
    if (!open) {
      watchLogs(null);
      section.replaceChildren();
      return Promise.resolve();
    }
    section.replaceChildren(h("p", { class: "topo-logs__note" }, "Loading the logs…"));
    const loaded = loadLogs(node, section);
    watchLogs(node);
    return loaded;
  };

  const select = (id) => {
    if (state.logs !== id) {
      state.logs = null; // the logs stay open while the same node is shown again
      watchLogs(null);
    }
    const again = state.selected === id;
    state.selected = id;
    applySelection();
    const node = state.byId.get(id);
    const { parents, children } = neighbours(id, state.prepared);
    const channels = node.kind === "sensor" ? children : node.kind === "channel" ? [node] : [];
    const editRef = node.ref ?? (node.kind === "channel" ? parents[0].ref : null);
    const content = renderPanel(node, {
      parents,
      channels,
      topics: topicsOf(id, state.prepared),
      editRef,
      live: state.live,
      urls,
      now: seconds(),
    });
    // The panel is drawn again when the same node is shown again, e.g. after the nodes changed: keep the logs shown
    // and the scroll position, so that nothing flickers and open tracebacks stay open
    const shownLogs = state.logs === id ? panel.querySelector(".topo-logs") : null;
    const scrollTop = again ? panel.scrollTop : 0;
    panel.replaceChildren(closeButton("Close details", deselect), ...content.flat().filter(Boolean));
    panel.hidden = false;
    const loads = [];
    const logsButton = panel.querySelector("[data-logs]");
    if (logsButton) {
      logsButton.addEventListener("click", () => showLogs(node, state.logs !== id));
      if (shownLogs) {
        panel.querySelector(".topo-logs").replaceWith(shownLogs);
        setLogsButton(logsButton, true);
        loads.push(loadLogs(node, shownLogs)); // Drawn again only if they changed
      }
    }
    panel.scrollTop = scrollTop;
    const modified = panel.querySelector("[data-field='modified']");
    if (modified) {
      loads.push(
        getJSON(`${urls.documentUrl}${node.ref.collection}/${node.ref.id}/`, { fetchFn })
          .then((doc) => formatDateTime(doc.date_modified))
          .catch(() => "–")
          .then((value) => (modified.textContent = value)),
      );
    }
    for (const slot of panel.querySelectorAll("[data-sparkline]")) {
      const topic = slot.dataset.sparkline;
      loads.push(
        getJSON(`${urls.historyUrl}?topic=${encodeURIComponent(topic)}`, { fetchFn })
          .then((list) => (list ?? []).find((entry) => entry.topic === topic)?.values ?? [])
          .catch(() => [])
          .then((values) => slot.replaceChildren(renderSparkline(values))),
      );
    }
    return Promise.all(loads);
  };

  /**
   * Draw the graph with the filters of the toolbar. The search is applied on every redraw (a change of the configuration
   * or of the devices too): only the branches with a hit are drawn.
   */
  const renderStage = () => {
    const filtered = filterGraph(state.prepared, {
      channels: state.channels,
      disabled: !state.hideDisabled,
      inactive: !state.hideInactive,
      unconfigured: state.unconfiguredOnly,
      hideUnconfigured: state.hideUnconfigured,
    });
    const { matched, ...visible } = searchGraph(filtered, state.query);
    for (const [kind, count] of Object.entries(nodeCounts(state.prepared.nodes, visible.nodes))) {
      showCount(counts[kind], count);
    }
    noMatch.hidden = visible.nodes.length > 0 || (matched === null && !state.unconfiguredOnly);
    noMatch.textContent =
      matched === null ? "No device without a sensor config was found." : `Nothing matches “${state.query.trim()}”.`;
    const forest = buildForest(visible);
    const layout = layoutForest(forest);
    stage.style.width = `${layout.width}px`;
    stage.style.height = `${layout.height}px`;
    const svg = renderEdges(visible.edges, layout.positions, layout, {
      byId: state.byId,
      live: state.live,
      parents: treeParents(forest),
    });
    state.svg = svg;
    state.edges = visible.edges.map((edge, index) => ({ edge, el: svg.children[index] }));
    raiseLiveEdges(svg); // after indexing: this reorders the paths
    state.nodes = new Map(
      visible.nodes.map((node) => [
        node.id,
        renderNode(node, layout.positions[node.id], { live: state.live, onSelect: select, now: seconds() }),
      ]),
    );
    stage.replaceChildren(svg, ...renderColumnLabels(layout.columns), ...state.nodes.values());
    applySelection();
    applySearch(matched);
  };

  /** Load the graph again after a change of the configuration; keeps the selection if the node still exists. */
  const reloadGraph = async () => {
    try {
      graph = await getJSON(urls.graphUrl, { fetchFn });
    } catch {
      return; // the next change tries again; the header reports a lost connection
    }
    prepare();
    const next = renderStats();
    stats.replaceWith(next);
    stats = next;
    renderStage();
    updateLive();
    if (state.byId.has(state.selected)) {
      await select(state.selected);
    } else {
      deselect();
    }
  };
  const graphChanged = debounce(reloadGraph, RELOAD_DELAY, { setTimeoutFn, clearTimeoutFn });
  const stream = openConfigStream(socket, {
    onStatus: (status) => {
      liveLine.status = status;
      updateLiveLine();
    },
    onChange: (change) => {
      liveLine.last = { at: change.time ?? new Date(now()).toISOString(), user: change.user ?? null, outside: true };
      updateLiveLine();
      graphChanged();
    },
    onReset: graphChanged,
  });

  const subscriptions = [];
  const stop = () => {
    for (const unsubscribe of subscriptions.splice(0)) {
      unsubscribe();
    }
    watchLogs(null);
    stream?.close();
    root.ownerDocument.removeEventListener("keydown", onKeydown);
    cancelHover();
    filters.stop();
  };

  /** Apply the devices, Kraken nodes and hosts {devices, nodes, hosts}; the graph is drawn again only if they changed. */
  const applyDevices = async (devices) => {
    if (devicesKey(devices) === devicesKey(current())) {
      return;
    }
    // A host found or lost a device (the runtime links change), a node changed its label or state, a node connected
    // to or disconnected from a host, or a node that is only seen on MQTT came or went
    ({ devices: state.devices, nodes: state.krakens, hosts: state.hosts } = devices);
    prepare();
    renderStage();
    if (state.byId.has(state.selected)) {
      await select(state.selected);
    } else if (state.selected !== null) {
      deselect();
    }
    updateLive();
  };

  /** Load the live values and the devices from the JSON API. */
  const refresh = async () => {
    let devices;
    try {
      // A failing devices request keeps the current runtime links; the channels request reports the connection.
      [state.live, devices] = await Promise.all([
        getJSON(urls.channelsUrl, { fetchFn }).then(liveMap),
        fetchDevices().catch(current),
      ]);
    } catch (error) {
      // The header shows the "connection lost" / "session expired" notice; no redirect while the user reads the page.
      report(connectionState(error));
      return;
    }
    report("ok");
    await applyDevices(devices);
    updateLive();
  };

  // Ctrl+F goes to the search field first, pressed again to the browser's search
  subscriptions.push(findInSearchField(search, root.ownerDocument));
  search.addEventListener("input", () => {
    state.query = search.value;
    keepView();
    renderStage();
  });

  renderStage();
  // "Show in graph" links from the configuration pages: ?collection=<slug>&id=<document id> selects that node, unless
  // the search or the filters of the URL hide it.
  const params = new URLSearchParams(query);
  const linked = state.prepared.nodes.find(
    (node) => node.ref && node.ref.collection === params.get("collection") && node.ref.id === params.get("id"),
  );
  if (linked && state.nodes.has(linked.id)) {
    select(linked.id);
    state.nodes.get(linked.id).focus();
  }
  await refresh();
  // From now on the server pushes the changes; the first updates repeat what was just loaded.
  if (socket) {
    subscriptions.push(
      socket.subscribe("channels", (channels) => {
        state.live = liveMap(channels);
        updateLive();
      }),
      socket.subscribe("devices", (data) =>
        applyDevices({ devices: data.devices, nodes: data.nodes, hosts: data.hosts ?? [] }),
      ),
    );
  }
  return { state, select, refresh, stop, reloadGraph };
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.querySelector("#topology");
  return root ? mount(root) : null;
}

autoMount();
