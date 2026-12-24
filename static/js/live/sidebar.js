/** The sidebar of the live page: the channels grouped by sensor, with their latest values, a search and filters. */

import { h, icon, searchBox } from "../lib/dom.js";
import { filterMenu } from "../lib/filter_menu.js";
import { formatEngineering, formatRate } from "../lib/format.js";
import { replaceQuery } from "../lib/page.js";
import { groupTopics, matchesFilter } from "./channels.js";
import { DEFAULT_FILTERS, readFilters } from "./options.js";
import { formatTime } from "./stats.js";

export class Sidebar {
  /**
   * `store` is the ChannelStore of the page; `onToggle(topic, on)` is called when a channel is ticked or unticked. The
   * filters are kept in the URL of `win`.
   */
  constructor(store, { doc, win, onToggle }) {
    this.store = store;
    this.win = win;
    this.onToggle = onToggle;
    this.rows = new Map();
    this.groupEls = [];
    /** The labels of the folded groups. Kept when the sidebar is rebuilt, e.g. by a new channel list. */
    this.folded = new Set();
    /**
     * The groups folded while a filter text is typed. All groups are unfolded, when the filtering starts, so that the
     * matches are shown, and `folded` applies again, when the filter text is cleared.
     */
    this.foldedWhileFiltering = null;
    this.filters = readFilters(win.location.search);

    this.countEl = h("span", { class: "live-side__count" });
    const filter = searchBox("Filter channels", {
      placeholder: "Filter by topic or UUID…",
      on: { input: () => this.applyFilter() },
    });
    this.filterInput = filter.input;
    this.filterMenu = filterMenu(
      doc,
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
    this.el = h(
      "aside",
      { class: "card live-side", aria: { label: "Channels" } },
      h("div", { class: "live-side__head" }, h("h2", {}, "Channels"), this.countEl),
      filter.el,
      this.filterMenu.element,
      this.groupsEl,
      this.noMatchEl,
      h(
        "p",
        { class: "live-side__note" },
        "Channels also appear here when data arrives for a topic that is not in the config database.",
      ),
    );
  }

  /** Whether the sidebar has a row for the topic. */
  has(topic) {
    return this.rows.has(topic);
  }

  /** Build the groups and rows of all channels of the store. */
  rebuild() {
    this.rows.clear();
    this.groupEls = groupTopics(this.store.topics(), this.store.index).map((group, i) => {
      const id = `live-group-${i}`;
      const rows = group.topics.map((topic) => this.buildRow(topic));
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

  buildRow(topic) {
    const enabled = this.store.isEnabled(topic);
    const checkbox = h("input", { type: "checkbox", on: { change: () => this.onToggle(topic, checkbox.checked) } });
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
    this.rows.set(topic, { label, checkbox, swatch: enabled ? marker : null, value });
    this.updateRow(topic);
    return label;
  }

  updateRow(topic) {
    const { store } = this;
    const row = this.rows.get(topic);
    const point = store.latest(topic);
    const colour = store.colours.get(topic) ?? "";
    row.checkbox.checked = store.colours.has(topic);
    row.value.textContent = point ? formatEngineering(point.value, store.unitOf(topic) ?? "") : "no data";
    row.value.classList.toggle("live-channel__value--empty", !point);
    row.label.title = `Rate: ${formatRate(store.meta.get(topic)?.rate)} · Last: ${formatTime(point?.timestamp)}`;
    if (row.swatch) {
      row.swatch.style.background = colour;
      row.swatch.classList.toggle("live-swatch--on", Boolean(colour));
    }
  }

  updateRows() {
    for (const topic of this.rows.keys()) {
      this.updateRow(topic);
    }
  }

  setFilter(name, checked) {
    this.filters[name] = checked;
    this.filterMenu.showCount(this.filters);
    replaceQuery({ [name]: checked === DEFAULT_FILTERS[name] ? null : String(Number(checked)) }, this.win);
    this.applyFilter();
  }

  /** Show the channels that match the filter text and the filters; a plotted channel is never hidden by a filter. */
  applyFilter() {
    const { store } = this;
    const text = this.filterInput.value;
    const hidden = (topic) => this.filters.hideDisabled && !store.isEnabled(topic) && !store.selected.includes(topic);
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
        const show = matchesFilter(topic, group.label, text, store.uuidsOf(topic)) && !hidden(topic);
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
        group.topics.some((topic) => this.store.colours.has(topic)),
      );
    }
  }

  /** Show the number of known and plotted channels. */
  updateCount() {
    this.countEl.textContent = `${this.rows.size} known · ${this.store.selected.length} plotted`;
  }

  /** The labels of the groups folded now: while a filter text is typed, those folded since. */
  foldedGroups() {
    return this.foldedWhileFiltering ?? this.folded;
  }

  /** Fold or unfold a group. */
  toggleGroup(label) {
    const folded = this.foldedGroups();
    if (!folded.delete(label)) {
      folded.add(label);
    }
    this.applyFilter();
  }
}
