/**
 * The panel with the details of the selected node of the topology page (pages/topology.js), with the live values of its
 * channels and the logs of a Kraken node.
 */

import { getJSON } from "../lib/api.js";
import { closeButton, errorAlert, h } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";
import { ZERO_UUID } from "../config/nodes.js";
import { neighbours, topicsOf } from "./model.js";
import {
  LOG_LEVELS,
  channelValueText,
  channelValueTitle,
  onlineState,
  renderLogs,
  renderPanel,
  renderSparkline,
} from "./render.js";

function setLogsButton(button, open) {
  button.textContent = open ? "Hide logs" : "Show logs";
  button.setAttribute("aria-expanded", String(open));
}

export class DetailPanel {
  /**
   * `state` is the state of the page, with the graph and the live values; the panel sets `logs` (the id of the node
   * whose logs are shown) and `logsKey`. `urls` are the addresses of the page, the logs are pushed over `socket` (null:
   * no updates), `onClose()` is called by the close button and `now()` is the clock (ms) of the tooltips.
   */
  constructor(state, { urls, fetchFn, socket, now, onClose }) {
    this.state = state;
    this.deps = { urls, fetchFn, socket, now, onClose };
    this.unwatchLogs = null;
    // Floats in the upper right corner of the graph while a node is selected
    this.el = h("aside", {
      class: "card card--accent topo-panel",
      hidden: true,
      aria: { label: "Selected node", live: "polite" },
    });
  }

  /** Show a node. `again`: it is shown already, e.g. the nodes changed. Resolves once its details are loaded. */
  show(id, again) {
    const { state, el } = this;
    const { urls, now, onClose } = this.deps;
    if (state.logs !== id) {
      state.logs = null; // the logs stay open while the same node is shown again
      this.watchLogs(null);
    }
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
      now: now() / 1000,
    });
    // The panel is drawn again when the same node is shown again: keep the logs shown and the scroll position, so that
    // nothing flickers and open tracebacks stay open
    const shownLogs = state.logs === id ? el.querySelector(".topo-logs") : null;
    const scrollTop = again ? el.scrollTop : 0;
    el.replaceChildren(closeButton("Close details", onClose), ...content.flat().filter(Boolean));
    el.hidden = false;
    const loads = [];
    const logsButton = el.querySelector("[data-logs]");
    if (logsButton) {
      logsButton.addEventListener("click", () => this.showLogs(node, state.logs !== id));
      if (shownLogs) {
        el.querySelector(".topo-logs").replaceWith(shownLogs);
        setLogsButton(logsButton, true);
        loads.push(this.loadLogs(node, shownLogs)); // Drawn again only if they changed
      }
    }
    el.scrollTop = scrollTop;
    return Promise.all([...loads, ...this.loadDetails(node)]);
  }

  /** Load the date of the last change of the node and the sparklines of its channels: a list of promises. */
  loadDetails(node) {
    const { urls, fetchFn } = this.deps;
    const loads = [];
    const modified = this.el.querySelector("[data-field='modified']");
    if (modified) {
      loads.push(
        getJSON(`${urls.documentUrl}${node.ref.collection}/${node.ref.id}/`, { fetchFn })
          .then((doc) => formatDateTime(doc.date_modified))
          .catch(() => "–")
          .then((value) => (modified.textContent = value)),
      );
    }
    for (const slot of this.el.querySelectorAll("[data-sparkline]")) {
      const topic = slot.dataset.sparkline;
      loads.push(
        getJSON(`${urls.historyUrl}?topic=${encodeURIComponent(topic)}`, { fetchFn })
          .then((list) => (list ?? []).find((entry) => entry.topic === topic)?.values ?? [])
          .catch(() => [])
          .then((values) => slot.replaceChildren(renderSparkline(values))),
      );
    }
    return loads;
  }

  hide() {
    this.state.logs = null;
    this.watchLogs(null);
    this.el.hidden = true;
    this.el.replaceChildren();
  }

  /** Show the live values of the channels in the panel. */
  updateValues() {
    const { byId, live } = this.state;
    const time = this.deps.now() / 1000;
    for (const el of this.el.querySelectorAll("[data-value]")) {
      const channel = byId.get(`channel:${el.dataset.value}`);
      el.textContent = channelValueText(channel, live);
      const title = channelValueTitle(channel, live, time);
      if (title) {
        el.title = title;
      } else {
        el.removeAttribute("title");
      }
    }
  }

  // ---- The logs of a Kraken node ----

  /** Show or hide the logs section; the logs are loaded when it is shown and follow the pushed changes. */
  showLogs(node, open) {
    const { state } = this;
    const section = this.el.querySelector(".topo-logs");
    state.logs = open ? node.id : null;
    state.logsKey = null;
    setLogsButton(this.el.querySelector("[data-logs]"), open);
    section.hidden = !open;
    if (!open) {
      this.watchLogs(null);
      section.replaceChildren();
      return Promise.resolve();
    }
    section.replaceChildren(h("p", { class: "topo-logs__note" }, "Loading the logs…"));
    const loaded = this.loadLogs(node, section);
    this.watchLogs(node);
    return loaded;
  }

  /** Show the logs pushed for the Kraken node `node` (or nothing: null) in the logs section. */
  watchLogs(node) {
    const { state } = this;
    const { socket } = this.deps;
    this.unwatchLogs?.();
    this.unwatchLogs = null;
    if (node && socket) {
      this.unwatchLogs = socket.subscribe(`logs:${node.data.node_id.toLowerCase()}`, (logs) => {
        const section = this.el.querySelector(".topo-logs");
        if (section) {
          this.showLogsData(state.byId.get(state.logs), section, logs);
        }
      });
    }
  }

  /**
   * Load the logs of the Kraken node. If they cannot be loaded, the logs shown are kept; without logs, the error is
   * shown.
   */
  async loadLogs(node, section) {
    const { urls, fetchFn } = this.deps;
    let logs;
    try {
      logs = await getJSON(urls.nodeLogsUrl.replace(ZERO_UUID, node.data.node_id.toLowerCase()), { fetchFn });
    } catch (error) {
      if (this.state.logsKey === null && this.el.contains(section)) {
        section.replaceChildren(errorAlert(`Could not load the logs: ${error.message}`));
      }
      return;
    }
    this.showLogsData(node, section, logs);
  }

  /**
   * Show the logs of the Kraken node in the logs section. They are rendered again only if they changed, so that open
   * tracebacks stay open.
   */
  showLogsData(node, section, logs) {
    const online = onlineState(node);
    const key = JSON.stringify([LOG_LEVELS.map(([kind]) => logs[kind]), online]);
    if (key === this.state.logsKey || !this.el.contains(section)) {
      return;
    }
    this.state.logsKey = key;
    section.replaceChildren(...renderLogs(logs, online).filter(Boolean));
  }
}
