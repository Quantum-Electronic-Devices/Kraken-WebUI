/** Pure helpers for the uPlot charts: colours, grouping by unit, data alignment and axis labels. */

import { formatClock, formatValue } from "../lib/format.js";

/** The QED palette: red, white, amber, then colours that differ in lightness. Cycled if exhausted. */
export const PALETTE = [
  "#ff2d21",
  "#ffffff",
  "#ffbc40",
  "#ff8a82",
  "#9a9a9a",
  "#ffd789",
  "#b31f17",
  "#5c5c5c",
  "#c78a1c",
];

/** Theme colours for the canvas (CSS variables are not available there). */
export const THEME = {
  axis: "#b8b8b8",
  grid: "#1c1c1c",
  tick: "#3a3a3a",
  font: "11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
};

/** The first palette colour not in `used`, or the palette cycled by the number of used colours. */
export function nextColour(used) {
  const free = PALETTE.find((colour) => !used.includes(colour));
  return free ?? PALETTE[used.length % PALETTE.length];
}

/**
 * Group topics into charts by unit: units in order of first appearance, at most `perChart` units per chart (the
 * first on the left axis, the second on the right). Returns [{units: [...], topics: [...]}].
 */
export function groupCharts(topics, unitOf, perChart = 2) {
  const units = [...new Set(topics.map(unitOf))];
  const charts = [];
  for (let i = 0; i < units.length; i += perChart) {
    const chartUnits = units.slice(i, i + perChart);
    charts.push({ units: chartUnits, topics: topics.filter((topic) => chartUnits.includes(unitOf(topic))) });
  }
  return charts;
}

/**
 * Align columns {timestamps, values} on the union of their timestamps for uPlot: [xs, ys1, ys2, ...]. A missing
 * point is undefined (uPlot joins the line over it), a NaN point stays null (uPlot draws a gap).
 */
export function joinSeries(series) {
  const xs = [...new Set(series.flatMap((s) => s.timestamps))].sort((a, b) => a - b);
  const position = new Map(xs.map((x, i) => [x, i]));
  const ys = series.map(({ timestamps, values }) => {
    const column = new Array(xs.length).fill(undefined);
    timestamps.forEach((t, i) => {
      column[position.get(t)] = values[i];
    });
    return column;
  });
  return [xs, ...ys];
}

const PREFIXES = { "-12": "p", "-9": "n", "-6": "µ", "-3": "m", 0: "" };

/**
 * Offset display for an axis whose range is tiny compared to its magnitude (a 10 V reference varying by µV): the
 * ticks show the deviation from a round offset in a scaled unit. Returns {offset, factor, exponent, prefix} or null.
 */
export function axisOffset(min, max) {
  if (!Number.isFinite(min) || !Number.isFinite(max) || !(max > min)) {
    return null;
  }
  const span = max - min;
  const mid = (min + max) / 2;
  if (span / Math.abs(mid) >= 1e-4) {
    return null;
  }
  const step = 10 ** Math.ceil(Math.log10(span * 100));
  const offset = Math.round(mid / step) * step;
  const deviation = Math.max(Math.abs(min - offset), Math.abs(max - offset));
  const exponent = Math.min(0, Math.max(-12, Math.floor(Math.log10(deviation) / 3) * 3));
  return { offset, factor: 10 ** exponent, exponent, prefix: PREFIXES[exponent] };
}

/** The note shown next to a chart title for an offset axis: "offset 10 V · µV scale". */
export function offsetNote(info, unit) {
  const exponent = engineeringExponent(Math.abs(info.offset));
  const mantissa = Number((info.offset / 10 ** exponent).toPrecision(12)).toString();
  const offset = exponent ? `${mantissa}e${exponent}` : mantissa;
  const scale = unit ? `${info.prefix}${unit}` : `×1e${info.exponent}`;
  return `offset ${offset}${unit ? ` ${unit}` : ""} · ${scale} scale`;
}

/** The number of decimals needed to show multiples of the increment exactly (0 to 12). */
export function incrementDecimals(increment) {
  let decimals = 0;
  while (decimals < 12) {
    const scaled = increment * 10 ** decimals;
    if (Math.abs(Math.round(scaled) - scaled) <= 1e-6 * scaled) {
      break;
    }
    decimals += 1;
  }
  return decimals;
}

/**
 * The exponent (a multiple of 3) of the engineering notation of numbers up to `magnitude`, e.g. 3 for 1500 (1.5e3):
 * used from 1000 up and from 0.001 down, else 0.
 */
export function engineeringExponent(magnitude) {
  if (!(magnitude > 0) || (magnitude > 1e-3 && magnitude < 1e3) || !Number.isFinite(magnitude)) {
    return 0;
  }
  // The decimal exponent of toExponential() is exact, unlike Math.log10() for some powers of ten
  const decimal = Number(magnitude.toExponential().split("e")[1]);
  return Math.floor(decimal / 3) * 3;
}

/** A value of a plot (the legend): in engineering notation from 1000 up and from 0.001 down, e.g. "1.5e3 V". */
export function formatPlotValue(value, unit = "") {
  const exponent = typeof value === "number" ? engineeringExponent(Math.abs(value)) : 0;
  if (exponent === 0) {
    return formatValue(value, unit);
  }
  let mantissa = Number((value / 10 ** exponent).toPrecision(6));
  let shift = exponent;
  if (Math.abs(mantissa) >= 1000) {
    // Rounded up to the next power of ten, e.g. 999.9999e3 → 1e6
    mantissa = Number((mantissa / 1000).toPrecision(6));
    shift += 3;
  }
  return formatValue(`${mantissa}e${shift}`, unit);
}

/**
 * Tick labels for the splits of a value axis, relative to the offset if one is given. Without an offset, an axis up to
 * 1000 and more, or only up to 0.001, has its labels in engineering notation with the same exponent, e.g. "1.5e3".
 */
export function tickLabels(splits, info = null) {
  const exponent = info ? 0 : engineeringExponent(Math.max(0, ...splits.map((v) => Math.abs(v))));
  const factor = info ? info.factor : 10 ** exponent;
  const scaled = splits.map((v) => (info ? v - info.offset : v) / factor);
  const increment = scaled.length > 1 ? Math.abs(scaled[1] - scaled[0]) : 0;
  const decimals = increment > 0 ? incrementDecimals(increment) : null;
  return scaled.map((v) => {
    let text = decimals === null ? Number(v.toPrecision(6)).toString() : v.toFixed(decimals);
    text = /^-0(\.0*)?$/.test(text) ? text.slice(1) : text;
    return exponent && Number(text) !== 0 ? `${text}e${exponent}` : text;
  });
}

/** The width in CSS pixels of a value axis for its labels. */
export function axisSize(labels) {
  const longest = Math.max(0, ...(labels ?? []).map((label) => String(label).length));
  return Math.max(36, longest * 7 + 16);
}

/** Tick labels of the time axis in local 24 h time: HH:MM, or HH:MM:SS if the ticks are less than a minute apart. */
export function timeTickLabels(splits) {
  const seconds = splits.length > 1 && splits[1] - splits[0] < 60;
  return splits.map((split) => formatClock(new Date(split * 1000), { seconds }));
}
