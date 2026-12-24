/** The statistics table of the live page: one row per line of the plots. */

import { h } from "../lib/dom.js";
import { computeStats, formatCount, formatStat, formatStd, statExponent } from "./stats.js";

const COLUMNS = ["Channel", "Last", "Mean", "Std dev", "Min", "Max", "Points"];

/** A topic that may wrap after each "/" of its levels, e.g. in the narrow label column of the statistics table. */
export function breakableTopic(topic) {
  return topic.split("/").flatMap((level, i) => (i ? [h("wbr"), `/${level}`] : [level]));
}

export class StatsTable {
  constructor() {
    this.precision = new Map(); // line key -> {std, exponent} of its row, for the tooltips of the plots
    this.captionEl = h("caption", {});
    this.body = h("tbody");
    this.el = h(
      "table",
      { class: "table live-stats" },
      this.captionEl,
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          COLUMNS.map((column) => h("th", { scope: "col" }, column)),
        ),
      ),
      this.body,
    );
  }

  /** Show the statistics of `series` (see ChannelStore.visibleSeries()) under the text `caption`. */
  render(series, caption) {
    this.captionEl.textContent = caption;
    this.precision.clear();
    const rows = series.map((line) => this.buildRow(line));
    if (!rows.length) {
      rows.push(h("tr", {}, h("td", { colspan: "7", class: "live-stats__empty" }, "No channels selected.")));
    }
    this.body.replaceChildren(...rows);
  }

  buildRow({ key, label, unit, colour, values }) {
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
        breakableTopic(label),
        unit ? h("span", { class: "live-stats__unit" }, ` ${unit}`) : null,
      ),
      cells,
      h("td", { dataset: { label: "Points" } }, formatCount(stats.points)),
    );
  }
}
