/**
 * The graph of the topology page (pages/topology.js) and the tiles with the numbers above it: drawing, the highlighted
 * lineage of the node under the pointer or selected, the hits of the search and the live values.
 */

import { h } from "../lib/dom.js";
import { layoutForest, treeParents } from "./layout.js";
import { buildForest, filterGraph, lineage, nodeCounts, receivingCount, searchGraph } from "./model.js";
import {
  isLiveEdge,
  raiseLiveEdges,
  renderChannelValue,
  renderColumnLabels,
  renderEdges,
  renderNode,
  showCount,
  statTile,
} from "./render.js";

/**
 * The time the pointer has to rest on a node (`on`), or off the nodes (`off`), before the highlighted lineage follows
 * it (ms). Leaving the nodes waits longer, so that crossing the gap between two nodes does not fade the graph back.
 */
export const HOVER_DELAY = Object.freeze({ on: 10, off: 250 });

const TILES = { kraken: "Kraken nodes", host: "Hosts", sensor: "Sensors", channel: "Channels" };

/** Draw the live edges above the others and the highlighted edges (see Stage.applyFocus()) above all. */
function raiseEdges(svg) {
  raiseLiveEdges(svg);
  svg.append(...svg.querySelectorAll(".topo-edge--focus"));
}

export class Stage {
  /**
   * `state` is the state of the page, with the graph (`prepared`, `stats`, `byId`), the live values, the selected node
   * and the view (see topology/view.js); the stage sets the nodes and edges drawn. `onSelect(id)` is called when a node
   * is clicked, `now()` is the clock (ms) of the tooltips of the values.
   */
  constructor(state, { onSelect, now, setTimeoutFn, clearTimeoutFn }) {
    this.state = state;
    this.deps = { onSelect, now, setTimeoutFn, clearTimeoutFn };
    this.el = h("div", { class: "topo-stage" });
    this.noMatch = h("p", { class: "topo-no-match muted", role: "status", hidden: true });
    this.canvas = h("div", { class: "topo-canvas" }, this.noMatch, this.el);
    this.stats = this.renderStats();
    // The pointer has to rest on a node (or off the nodes) for HOVER_DELAY before the focus follows it, so that moving
    // across the graph does not flicker. The keyboard focus is followed at once.
    this.hoverTimer = null;
    for (const type of ["pointerover", "pointerout", "focusin", "focusout"]) {
      this.el.addEventListener(type, (event) => this.hover(event));
    }
  }

  // ---- The tiles ----

  /** Create the tiles. render() sets the numbers of the nodes, updateValues() the number of the receiving channels. */
  renderStats() {
    this.receiving = h("div", { class: "stat__value" }, `0 / ${this.state.stats.channels}`);
    const tiles = Object.entries(TILES).map(([kind, label]) => [kind, statTile(label, "")]);
    // The values of the tiles of the counted node kinds: the nodes drawn and hidden
    this.counts = Object.fromEntries(tiles.map(([kind, tile]) => [kind, tile.querySelector(".stat__value")]));
    return h(
      "div",
      { class: "stat-grid topo-stats" },
      ...tiles.map(([, tile]) => tile),
      h("div", { class: "stat stat--accent" }, h("div", { class: "stat__label" }, "Receiving data"), this.receiving),
    );
  }

  /** Replace the tiles after the graph was loaded again. */
  resetStats() {
    const next = this.renderStats();
    this.stats.replaceWith(next);
    this.stats = next;
  }

  // ---- The graph ----

  /**
   * Draw the graph with the filters of the toolbar. The search is applied on every redraw (a change of the
   * configuration or of the devices too): only the branches with a hit are drawn.
   */
  render() {
    const { state } = this;
    const { onSelect, now } = this.deps;
    const filtered = filterGraph(state.prepared, {
      channels: state.channels,
      disabled: !state.hideDisabled,
      inactive: !state.hideInactive,
      unconfigured: state.unconfiguredOnly,
      hideUnconfigured: state.hideUnconfigured,
    });
    const { matched, ...visible } = searchGraph(filtered, state.query);
    for (const [kind, count] of Object.entries(nodeCounts(state.prepared.nodes, visible.nodes))) {
      showCount(this.counts[kind], count);
    }
    this.noMatch.hidden = visible.nodes.length > 0 || (matched === null && !state.unconfiguredOnly);
    this.noMatch.textContent =
      matched === null ? "No device without a sensor config was found." : `Nothing matches “${state.query.trim()}”.`;
    const forest = buildForest(visible);
    const layout = layoutForest(forest);
    this.el.style.width = `${layout.width}px`;
    this.el.style.height = `${layout.height}px`;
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
        renderNode(node, layout.positions[node.id], { live: state.live, onSelect, now: now() / 1000 }),
      ]),
    );
    this.el.replaceChildren(svg, ...renderColumnLabels(layout.columns), ...state.nodes.values());
    this.applySelection();
    this.applySearch(matched);
  }

  /** Show the live values in the nodes, on the edges and in the tile. */
  updateValues() {
    const { state } = this;
    const time = this.deps.now() / 1000;
    this.receiving.textContent = `${receivingCount(state.prepared.nodes, state.live)} / ${state.stats.channels}`;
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
  }

  /** Dim the nodes shown only as the path to or the part below a hit of the search, and the edges not between hits. */
  applySearch(matched) {
    for (const [id, el] of this.state.nodes) {
      el.classList.toggle("topo-node--dim", matched !== null && !matched.has(id));
    }
    for (const { edge, el } of this.state.edges) {
      el.classList.toggle(
        "topo-edge--dim",
        matched !== null && !(matched.has(edge.source) && matched.has(edge.target)),
      );
    }
  }

  // ---- The selected node and the node under the pointer ----

  applySelection() {
    const { nodes, selected } = this.state;
    for (const [id, el] of nodes) {
      el.classList.toggle("topo-node--selected", id === selected);
      el.setAttribute("aria-pressed", String(id === selected));
    }
    this.applyFocus();
  }

  /**
   * Highlight the lineage (see lineage()) of the hovered node, else of the selected one, and fade everything else. The
   * highlighted edges are drawn on top.
   */
  applyFocus() {
    const { state } = this;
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
    for (const { edge, el } of state.edges) {
      el.classList.toggle("topo-edge--focus", focus !== null && focus.edges.has(edge));
      el.classList.toggle("topo-edge--faded", focus !== null && !focus.edges.has(edge));
    }
    raiseEdges(state.svg);
  }

  /** The pointer or the keyboard focus entered or left an element of the graph. */
  hover(event) {
    const { state } = this;
    const { setTimeoutFn } = this.deps;
    // Leaving a node for another one (or for a child element of the same node) is no change
    const leaving = event.type === "pointerout" || event.type === "focusout";
    const id = (leaving ? event.relatedTarget : event.target)?.closest?.(".topo-node")?.dataset.id ?? null;
    const follow = () => {
      this.hoverTimer = null;
      if (id !== state.hovered) {
        state.hovered = id;
        this.applyFocus();
      }
    };
    this.cancelHover();
    if (event.type.startsWith("focus")) {
      follow();
    } else {
      this.hoverTimer = setTimeoutFn(follow, id === null ? HOVER_DELAY.off : HOVER_DELAY.on);
    }
  }

  cancelHover() {
    const { clearTimeoutFn } = this.deps;
    if (this.hoverTimer !== null) {
      clearTimeoutFn(this.hoverTimer);
      this.hoverTimer = null;
    }
  }
}
