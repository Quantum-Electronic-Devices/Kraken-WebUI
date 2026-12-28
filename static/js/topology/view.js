/**
 * What the topology page shows of the graph (pages/topology.js): the search text and the filters of its toolbar. They
 * are kept in the query string of the page, so that they survive a reload.
 */

import { h, searchBox } from "../lib/dom.js";
import { filterMenu, filterParams, readFilters } from "../lib/filter_menu.js";
import { findInSearchField, replaceQuery } from "../lib/page.js";

/** The filters of the graph and their defaults: the options of the "Filters" dropdown, sorted by their labels. */
export const DEFAULT_FILTERS = Object.freeze({
  channels: true,
  hideDisabled: true,
  hideInactive: true,
  hideUnconfigured: true,
  unconfiguredOnly: false,
});
/** Filters that exclude each other: checking one unchecks the other. */
const EXCLUSIVE_FILTERS = Object.freeze({
  unconfiguredOnly: "hideUnconfigured",
  hideUnconfigured: "unconfiguredOnly",
});
/**
 * The search text (?search=) and the filters (?<filter>=1 or 0) of the query string `search`. Missing and invalid
 * values give the defaults; of two filters that exclude each other, the one changed from its default wins.
 */
export function readView(search) {
  const query = new URLSearchParams(search).get("search") ?? "";
  const view = { query, ...readFilters(search, DEFAULT_FILTERS) };
  for (const [name, other] of Object.entries(EXCLUSIVE_FILTERS)) {
    if (view[name] && !DEFAULT_FILTERS[name]) {
      view[other] = false;
    }
  }
  return view;
}

/** The query parameters of the search text and the filters for replaceQuery(); those with the default are removed. */
export function viewParams(state) {
  return { search: state.query || null, ...filterParams(state, DEFAULT_FILTERS) };
}

/** The options of the "Filters" dropdown. */
const FILTER_OPTIONS = [
  { name: "channels", label: "Channels", description: "Show the channels (MQTT topics) sensors publish to" },
  {
    name: "hideDisabled",
    label: "Hide disabled",
    description: "Hide disabled hosts, sensors and channels, and their entries",
  },
  {
    name: "hideInactive",
    label: "Hide inactive nodes",
    description: "Hide Kraken nodes that serve no host",
  },
  { name: "hideUnconfigured", label: "Hide unconfigured", description: "Hide devices without a sensor config" },
  {
    name: "unconfiguredOnly",
    label: "Unconfigured only",
    description: "Show only discovered devices without a config",
  },
];

export class Toolbar {
  /**
   * `state` holds the search text (`query`) and the filters, see readView(). They change with the toolbar, which then
   * replaces the query string with `history` and calls `onChange()`.
   */
  constructor(doc, state, { location, history, onChange }) {
    this.doc = doc;
    this.state = state;
    this.onChange = () => {
      replaceQuery(viewParams(state), { location, history });
      onChange();
    };
    const searchField = searchBox("Search", { placeholder: "Label, topic, UID or UUID…" });
    this.search = searchField.input;
    this.search.value = state.query;
    // The number of the filters that differ from the default is shown on the button of the dropdown
    this.filters = filterMenu(doc, FILTER_OPTIONS, DEFAULT_FILTERS, state, (name, checked) =>
      this.setFilter(name, checked),
    );
    this.el = h("div", { class: "topo-toolbar" }, searchField.el, this.filters.element);
    this.stopFind = null;
  }

  setFilter(name, checked) {
    const { state, filters } = this;
    state[name] = checked;
    const other = EXCLUSIVE_FILTERS[name];
    if (other && checked) {
      state[other] = false;
      filters.setChecked(other, false);
    }
    filters.showCount(state);
    this.onChange();
  }

  /** Follow the search field, once the graph is shown. */
  start() {
    // Ctrl+F goes to the search field first, pressed again to the browser's search
    this.stopFind = findInSearchField(this.search, this.doc);
    this.search.addEventListener("input", () => {
      this.state.query = this.search.value;
      this.onChange();
    });
  }

  /** Close the dropdown. Returns whether it was open. */
  close() {
    return this.filters.close();
  }

  stop() {
    this.stopFind();
    this.filters.stop();
  }
}
