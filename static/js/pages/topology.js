/**
 * The topology page: Kraken nodes -> hosts -> sensors -> channels, with live values and a detail panel.
 *
 * The mount element (#topology) carries the URLs in data-* attributes: graphUrl, channelsUrl, historyUrl, devicesUrl
 * (the devices the hosts of the Kraken nodes see: runtime-matched sensors are linked to these hosts only), liveUrl,
 * configUrl (the configuration pages), nodeLogsUrl (the logs of the Kraken node with the zero UUID; the page puts in
 * the id of the selected node), documentUrl (the configdb JSON API, used for the "Modified" date), schemaUrl (the
 * schema of the collections, for the names of the channels of the device types, see config/channels.js) and canEdit
 * ("true" if the user may create configs, e.g. for a device without one).
 *
 * The live values, the devices and the Kraken nodes, and the logs of the node in the panel are loaded once and then
 * pushed by the server over the WebSocket of the page (lib/socket.js) whenever they change. So are the changes of the
 * configuration database (config/stream.js): the graph is reloaded after changes.
 *
 * The parts of the page are in topology/: the toolbar (view.js), the graph (stage.js) and the panel (panel.js).
 */

import { getJSON, loginRedirect } from "../lib/api.js";
import { connectionState, reportConnection } from "../lib/connection.js";
import { clear, errorAlert, h } from "../lib/dom.js";
import { findLiveLine, readLast, readStatus, showLive, showRendered } from "../lib/live_line.js";
import { loadWithRetry, unavailableMessage } from "../lib/retry.js";
import { sharedSocket } from "../lib/socket.js";
import { knownNodeIds, setKnownNodes } from "../config/nodes.js";
import { LIVE_HINT, debounce, openConfigStream } from "../config/stream.js";
import { isEmptyGraph, liveMap, prepareGraph } from "../topology/model.js";
import { DetailPanel } from "../topology/panel.js";
import { renderLegend } from "../topology/render.js";
import { Stage } from "../topology/stage.js";
import { Toolbar, readView } from "../topology/view.js";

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
      "The topology is built from the configuration database. " +
        "Add a sensor host first, then the sensors connected to it.",
    ),
    h("a", { class: "button button--primary", href: `${urls.configUrl}hosts/new/` }, "Add a host"),
  );
}

/**
 * Load the graph, again every RETRY_INTERVAL ms (lib/retry.js) if the server or the configuration database is
 * unavailable; the error is shown in `body` meanwhile, without the toolbar. Resolves to undefined if there is no graph
 * to show.
 */
async function loadGraph(url, { root, toolbar, body, fetchFn, redirect, report, setTimeoutFn }) {
  let alert = null;
  let attempt = 0;
  const graph = await loadWithRetry(() => getJSON(url, { fetchFn }), {
    onError: (error) => {
      const connection = connectionState(error);
      if (connection === "expired") {
        // On the first load, go to the login page; later the header asks to log in again.
        if (attempt === 0) {
          redirect();
        } else {
          report(connection);
        }
        return;
      }
      attempt += 1;
      report(connection);
      toolbar.hidden = true;
      const message = graphErrorMessage(error);
      if (alert?.textContent !== message) {
        const next = errorAlert(message);
        alert ? alert.replaceWith(next) : body.append(next);
        alert = next;
      }
    },
    alive: () => root.isConnected, // else the page is gone
    setTimeoutFn,
  });
  if (graph !== undefined) {
    alert?.remove();
    toolbar.hidden = false;
  }
  return graph;
}

/** The devices the hosts see, the Kraken nodes and the hosts of an answer or a message of the server. */
const devicesOf = (data) => ({ devices: data.devices, nodes: data.nodes, hosts: data.hosts ?? [] });

/** Tells whether the graph must be drawn again: what it shows of the devices, Kraken nodes and hosts. */
const devicesKey = ({ devices, nodes, hosts }) =>
  JSON.stringify([
    devices.map((device) => [device.host_uuid, device.device_uuid, device.device_type ?? null]).sort(),
    nodes.map((node) => [node.node_id, node.online, node.label, node.hostname, node.address, node.version]),
    hosts.map((host) => [host.node_id, host.host_uuid, host.online]),
  ]);

/**
 * The device types by sensor collection: they name the channels of the devices that are online. Without them, the sids
 * are shown.
 */
async function fetchDeviceTypes(url, fetchFn) {
  const schema = url ? await getJSON(url, { fetchFn }) : { collections: [] };
  return Object.fromEntries(schema.collections.map((collection) => [collection.slug, collection.device_types]));
}

/** The "Live" line of the configuration under the title. Returns {el, update({status, last})}. */
function liveLine(doc) {
  // Rendered by the server with the current state (components/live_line.html), like on the configuration lists: the
  // change stream keeps it up to date
  const el = findLiveLine(doc);
  showRendered(el);
  const shown = { status: readStatus(el), last: readLast(el) };
  const update = (changes) => {
    Object.assign(shown, changes);
    showLive(el, shown.status, shown.last, LIVE_HINT);
  };
  return { el, update };
}

/**
 * Render the page into `root`, load the graph and the live values, then follow the updates of the live values, the
 * devices and the node logs pushed over `socket` (a LiveSocket, default: the socket of the page; null: no updates).
 *
 * `query` (default: location.search) may preselect a node with ?collection=<slug>&id=<document id>, and gives the
 * search text and the filters. Their changes replace the query string with `history` (see replaceQuery), so they
 * survive a reload. `now` (ms) is the clock of the value tooltips ("Last value 3 h ago"). If the config database or the
 * server is unavailable, the error is shown and the graph is loaded again every RETRY_INTERVAL ms, as long as `root` is
 * in the document. Changes of the configuration database (over `socket`) reload the graph, debounced by RELOAD_DELAY
 * ms. Resolves to a controller {state, select(id), refresh(), stop(), reloadGraph()} once the graph is shown, or to
 * null if there is no graph to show.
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
    krakens: [],
    hosts: [],
    ...readView(query), // the search text (query) and the filters
    nodes: new Map(),
    edges: [],
    svg: null, // the edges layer
    hovered: null, // the node under the pointer or with the keyboard focus
  };

  const line = liveLine(root.ownerDocument);
  const toolbar = new Toolbar(root.ownerDocument, state, { location, history, onChange: () => stage.render() });
  const body = h("div", { class: "topo-body" });
  clear(root).append(
    h(
      "section",
      { class: "split__main" },
      h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Sensor topology"), line.el), toolbar.el),
      body,
    ),
  );
  const loading = { root, toolbar: toolbar.el, body, fetchFn, redirect, report, setTimeoutFn };
  let graph = await loadGraph(urls.graphUrl, loading);
  if (graph === undefined) {
    return null;
  }
  if (isEmptyGraph(graph)) {
    toolbar.el.hidden = true;
    body.append(emptyState(urls));
    return null;
  }

  // The devices the hosts see, the status of the Kraken nodes (their labels, hostnames, addresses and online state) and
  // whether they are connected to their hosts. If they cannot be loaded, no node is found: all are offline.
  const fetchDevices = () => getJSON(urls.devicesUrl, { fetchFn }).then(devicesOf);
  const current = () => ({ devices: state.devices, nodes: state.krakens, hosts: state.hosts });
  const setDevices = ({ devices, nodes, hosts }) => Object.assign(state, { devices, krakens: nodes, hosts });
  const [devicesData, deviceTypes] = await Promise.all([
    fetchDevices().catch(current),
    fetchDeviceTypes(urls.schemaUrl, fetchFn).catch(() => ({})),
  ]);
  setDevices(devicesData);
  const prepare = () => {
    setKnownNodes(state.krakens);
    state.prepared = prepareGraph(graph, state.devices, knownNodeIds(), state.hosts, deviceTypes);
    state.stats = graph.stats;
    state.byId = new Map(state.prepared.nodes.map((node) => [node.id, node]));
  };
  prepare();

  const select = (id) => {
    const again = state.selected === id;
    state.selected = id;
    stage.applySelection();
    return panel.show(id, again);
  };
  const deselect = () => {
    state.selected = null;
    stage.applySelection();
    panel.hide();
  };
  const stage = new Stage(state, { onSelect: select, now, setTimeoutFn, clearTimeoutFn });
  const panel = new DetailPanel(state, { urls, fetchFn, socket, now, onClose: deselect });
  body.append(stage.stats, h("div", { class: "topo-graph" }, stage.canvas, panel.el), renderLegend());
  const updateLive = () => {
    stage.updateValues();
    panel.updateValues();
  };
  const onKeydown = (event) => {
    // Escape closes the dropdown first, then deselects the node
    if (event.key === "Escape" && !toolbar.close() && state.selected !== null) {
      deselect();
    }
  };
  root.ownerDocument.addEventListener("keydown", onKeydown);

  /** Load the graph again after a change of the configuration; keeps the selection if the node still exists. */
  const reloadGraph = async () => {
    try {
      graph = await getJSON(urls.graphUrl, { fetchFn });
    } catch {
      return; // the next change tries again; the header reports a lost connection
    }
    prepare();
    stage.resetStats();
    stage.render();
    updateLive();
    if (state.byId.has(state.selected)) {
      await select(state.selected);
    } else {
      deselect();
    }
  };
  const graphChanged = debounce(reloadGraph, RELOAD_DELAY, { setTimeoutFn, clearTimeoutFn });
  const stream = openConfigStream(socket, {
    onStatus: (status) => line.update({ status }),
    onChange: (change) => {
      const at = change.time ?? new Date(now()).toISOString();
      line.update({ last: { at, user: change.user ?? null, outside: true } });
      graphChanged();
    },
    onReset: graphChanged,
  });

  const subscriptions = [];
  const stop = () => {
    for (const unsubscribe of subscriptions.splice(0)) {
      unsubscribe();
    }
    panel.watchLogs(null);
    stream?.close();
    root.ownerDocument.removeEventListener("keydown", onKeydown);
    stage.cancelHover();
    toolbar.stop();
  };

  /**
   * Apply the devices, Kraken nodes and hosts {devices, nodes, hosts}; the graph is drawn again only if they changed.
   */
  const applyDevices = async (devices) => {
    if (devicesKey(devices) === devicesKey(current())) {
      return;
    }
    // A host found or lost a device (the runtime links change), a node changed its label or state, a node connected
    // to or disconnected from a host, or a node that is only seen on MQTT came or went
    setDevices(devices);
    prepare();
    stage.render();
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

  toolbar.start();
  stage.render();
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
      socket.subscribe("devices", (data) => applyDevices(devicesOf(data))),
    );
  }
  return { state, select, refresh, stop, reloadGraph };
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.querySelector("#topology");
  return root ? mount(root) : null;
}

autoMount();
