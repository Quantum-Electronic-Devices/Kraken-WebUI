/**
 * The floating tooltip of the live charts, like Grafana's: next to the pointer, the time at the cursor and one row per
 * line with its value, the line nearest to the pointer highlighted. A uPlot plugin; the position is a pure helper.
 */

import { h } from "../lib/dom.js";

/** The distance in CSS pixels between the pointer and the tooltip. */
export const TOOLTIP_GAP = 12;

/**
 * The position {left, top} of a box of `boxWidth` x `boxHeight` next to the pointer at (`left`, `top`) within `bounds`
 * ({left, top, right, bottom}; CSS pixels, all relative to the plot area): right of and below the pointer, flipped to
 * the left or up where it would leave the bounds. A box that fits on neither side keeps as close to its place as the
 * bounds allow.
 */
export function tooltipPosition({ left, top, boxWidth, boxHeight, bounds, gap = TOOLTIP_GAP }) {
  const place = (pointer, size, low, high) => {
    const after = pointer + gap;
    if (after + size <= high) {
      return after;
    }
    const before = pointer - gap - size;
    return before >= low ? before : Math.max(low, Math.min(after, high - size));
  };
  return {
    left: place(left, boxWidth, bounds.left, bounds.right),
    top: place(top, boxHeight, bounds.top, bounds.bottom),
  };
}

/** The index of the position nearest to `pointer`, ignoring null; -1 if there is none. */
export function nearestRow(pointer, positions) {
  let nearest = -1;
  positions.forEach((position, i) => {
    if (position !== null && (nearest < 0 || Math.abs(position - pointer) < Math.abs(positions[nearest] - pointer))) {
      nearest = i;
    }
  });
  return nearest;
}

/**
 * The uPlot plugin of the tooltip. `lines` are the lines of the chart in series order ({label, colour, format(value)},
 * `format` gets null for a line without a value at the cursor), `time(x)` formats the time of the cursor. The tooltip
 * repeats what the statistics table shows to assistive technology, so it is hidden from it.
 */
export function tooltipPlugin({ lines, time }) {
  let box;
  let timeEl;
  let rows;

  function init(u) {
    timeEl = h("div", { class: "live-tooltip__time" });
    rows = lines.map((line) => {
      const value = h("span", { class: "live-tooltip__value" });
      const row = h(
        "div",
        { class: "live-tooltip__row" },
        h("span", { class: "live-swatch live-swatch--on", style: { background: line.colour } }),
        h("span", { class: "live-tooltip__label" }, line.label),
        value,
      );
      return { row, value };
    });
    box = h(
      "div",
      { class: "live-tooltip", aria: { hidden: "true" }, hidden: true },
      timeEl,
      rows.map(({ row }) => row),
    );
    u.over.append(box);
    // uPlot follows the mouse only: a touch on the plot (a tap or a horizontal drag) moves the cursor the same way.
    const touch = (event) => {
      const rect = u.over.getBoundingClientRect();
      const [point] = event.touches;
      u.setCursor({ left: point.clientX - rect.left, top: point.clientY - rect.top });
    };
    u.over.addEventListener("touchstart", touch, { passive: true });
    u.over.addEventListener("touchmove", touch, { passive: true });
  }

  function setCursor(u) {
    const { idx, idxs, left, top } = u.cursor;
    if (idx === null || left < 0) {
      box.hidden = true;
      return;
    }
    timeEl.textContent = time(u.data[0][idx]);
    // uPlot gives each line the index of its point nearest to the cursor (idxs), null if it has none
    const positions = rows.map(({ row, value }, j) => {
      const series = u.series[j + 1];
      const index = idxs[j + 1];
      const y = index === null ? null : u.data[j + 1][index];
      row.hidden = !series.show;
      value.textContent = lines[j].format(y);
      return series.show && Number.isFinite(y) ? u.valToPos(y, series.scale) : null;
    });
    const nearest = nearestRow(top, positions);
    rows.forEach(({ row }, j) => row.classList.toggle("live-tooltip__row--nearest", j === nearest));
    box.hidden = false;
    // Within the chart (the axes and the legend included), which clips what is outside
    const plot = u.over.getBoundingClientRect();
    const chart = u.root.getBoundingClientRect();
    const position = tooltipPosition({
      left,
      top,
      boxWidth: box.offsetWidth,
      boxHeight: box.offsetHeight,
      bounds: {
        left: chart.left - plot.left,
        top: chart.top - plot.top,
        right: chart.right - plot.left,
        bottom: chart.bottom - plot.top,
      },
    });
    box.style.left = `${position.left}px`;
    box.style.top = `${position.top}px`;
  }

  return { hooks: { init, setCursor } };
}
