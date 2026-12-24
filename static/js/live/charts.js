/**
 * The charts of the live page: one uPlot chart per unit pair. A chart with a selected channel whose values are not
 * plotted (nothing of it falls into the window, or its newest values are ahead of it) shows a warning sign that tells
 * why (unplotted.js).
 */

import { h } from "../lib/dom.js";
import { THEME, axisSize, groupCharts, joinSeries, tickLabels, timeTickLabels } from "./plots.js";
import { formatLegend, formatTime } from "./stats.js";
import { tooltipPlugin } from "./tooltip.js";
import { plotWarning } from "./unplotted.js";

export const CHART_HEIGHT = 220;
export const NO_DATA_TEXT = "No data in this time window";

const unitLabel = (unit) => unit || "no unit";

export class Charts {
  /**
   * `store` is the ChannelStore of the page, `uPlot` the constructor and `precision` the {std, exponent} of the lines
   * in the statistics table (StatsTable.precision).
   */
  constructor(store, uPlot, precision) {
    this.store = store;
    this.uPlot = uPlot;
    this.precision = precision;
    this.charts = new Map();
    this.viewRange = { start: 0, end: 0 };
    this.el = h("div", { class: "live-plots" });
  }

  width() {
    return Math.max(300, this.el.clientWidth - 34);
  }

  /** Fit the charts to the width of the page. */
  resize() {
    for (const { chart } of this.charts.values()) {
      chart.setSize({ width: this.width(), height: CHART_HEIGHT });
    }
  }

  /**
   * Plot `series`, the visible points in the window `viewRange` (see ChannelStore.visibleSeries()). `clock` is the
   * server clock.
   */
  render(series, viewRange, clock) {
    this.viewRange = viewRange;
    const { store } = this;
    const groups = groupCharts(store.selected, (topic) => store.unitOf(topic)).map((group) => {
      const lines = series.filter((line) => group.topics.includes(line.topic));
      // A new SID changes the key: the chart is created again with a line for it.
      return { ...group, lines, key: JSON.stringify([group.units, lines.map((line) => [line.key, line.colour])]) };
    });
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
      entry.warning.show(store.unplotted(group, viewRange.start, clock));
      if (this.el.children[i] !== entry.card) {
        this.el.insertBefore(entry.card, this.el.children[i]); // new charts are appended first
      }
    });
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
    this.el.append(card);
    const chart = new this.uPlot(this.chartOptions(group), data, plot);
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
      width: this.width(),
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
            // With the decimals of the row of the line in the statistics table
            format: (value) => formatLegend(value, line.unit ?? "", this.precision.get(line.key)),
          })),
        }),
      ],
    };
  }

  destroy() {
    for (const { chart } of this.charts.values()) {
      chart.destroy();
    }
    this.charts.clear();
  }
}
