/** Statistics of the visible window, shown in the statistics table (also the text alternative of the plots). */

import { formatDateTime, formatEngineering, notationExponent } from "../lib/format.js";

/**
 * Compute the statistics of a list of values (number or null). Nulls (NaN) count as points but are excluded from
 * the statistics. The standard deviation is the sample standard deviation (n - 1), null for fewer than 2 values.
 * Returns {points, valid, last, mean, std, min, max}; last is the last value (null if it was NaN).
 */
export function computeStats(values) {
  let valid = 0;
  let mean = 0;
  let m2 = 0;
  let min = Infinity;
  let max = -Infinity;
  for (const value of values) {
    if (value === null || !Number.isFinite(value)) {
      continue;
    }
    // Welford's algorithm: numerically stable for values with a large offset, like a 10 V reference.
    valid += 1;
    const delta = value - mean;
    mean += delta / valid;
    m2 += delta * (value - mean);
    min = Math.min(min, value);
    max = Math.max(max, value);
  }
  const last = values.length ? values[values.length - 1] : null;
  return {
    points: values.length,
    valid,
    last: last === null || !Number.isFinite(last) ? null : last,
    mean: valid ? mean : null,
    std: valid > 1 ? Math.sqrt(m2 / (valid - 1)) : null,
    min: valid ? min : null,
    max: valid ? max : null,
  };
}

/** The number of decimals (0 to 12) that resolve one significant digit of a standard deviation; null without one. */
export function statDecimals(std) {
  if (std === null || !(std > 0)) {
    return null;
  }
  return Math.min(12, Math.max(0, -Math.floor(Math.log10(std))));
}

/**
 * The exponent of the engineering notation of the values of a row (last, mean, min, max): that of the largest one, see
 * notationExponent() of lib/format.js, so that all of them are shown alike.
 */
export function statExponent(stats) {
  const values = [stats.last, stats.mean, stats.min, stats.max].filter((value) => value !== null);
  return notationExponent(Math.max(0, ...values.map((value) => Math.abs(value))));
}

/**
 * Format a mean/min/max/last value with the decimals that resolve the standard deviation `std` (see statDecimals()), or
 * with 6 significant digits without one. With an `exponent`, in engineering notation (1.0136e3): the decimals resolve
 * the same step of the value.
 */
export function formatStat(value, std, exponent = 0) {
  if (value === null) {
    return "–";
  }
  const scaled = value / 10 ** exponent;
  const decimals =
    std === null || !(std > 0) ? null : Math.min(12, Math.max(0, exponent - Math.floor(Math.log10(std))));
  const text = decimals === null ? Number(scaled.toPrecision(6)).toString() : scaled.toFixed(decimals);
  return exponent && Number(text) !== 0 ? `${text}e${exponent}` : text;
}

/**
 * Format a value of a line in the tooltip of a plot like the statistics row of the line (see formatStat()), with the
 * unit: `precision` is {std, exponent} of the row. Without a standard deviation, with 6 significant digits like
 * formatEngineering(); null, NaN and infinite values become an en dash.
 */
export function formatLegend(value, unit, precision) {
  if (!(precision?.std > 0) || !Number.isFinite(value)) {
    return formatEngineering(value, unit);
  }
  const text = formatStat(value, precision.std, precision.exponent);
  return unit ? `${text} ${unit}` : text;
}

/** Format a standard deviation with 2 significant digits, from 1000 up and from 0.001 down in engineering notation. */
export function formatStd(std) {
  if (std === null) {
    return "–";
  }
  let exponent = notationExponent(std);
  let mantissa = Number((std / 10 ** exponent).toPrecision(2));
  if (mantissa >= 1000) {
    // Rounded up to the next power of ten, e.g. 999.7e-6 → 1e-3
    mantissa = Number((mantissa / 1000).toPrecision(2));
    exponent += 3;
  }
  return exponent ? `${mantissa}e${exponent}` : String(mantissa);
}

/** Format a point count with narrow no-break spaces as thousands separator: 3 000. */
export function formatCount(count) {
  return String(count).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

/** A Unix timestamp as local "YYYY-MM-DD HH:MM:SS", or an en dash. */
export function formatTime(timestamp) {
  return formatDateTime(timestamp, { seconds: true });
}
