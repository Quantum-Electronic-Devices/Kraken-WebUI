/** Statistics of the visible window, shown in the statistics table (also the text alternative of the plots). */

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

/** The number of decimals that resolve the given standard deviation (one significant digit of it), 0 to 12. */
export function statDecimals(std) {
  if (std === null || !(std > 0)) {
    return null;
  }
  return Math.min(12, Math.max(0, -Math.floor(Math.log10(std))));
}

/** Format a mean/min/max/last value with fixed decimals, or with 6 significant digits if decimals is null. */
export function formatStat(value, decimals) {
  if (value === null) {
    return "–";
  }
  return decimals === null ? Number(value.toPrecision(6)).toString() : value.toFixed(decimals);
}

/** Format a standard deviation with 2 significant digits, small values in exponent notation (1.2e-6). */
export function formatStd(std) {
  if (std === null) {
    return "–";
  }
  if (std !== 0 && std < 1e-3) {
    return std.toExponential(1).replace(".0e", "e");
  }
  return Number(std.toPrecision(2)).toString();
}

/** Format a point count with narrow no-break spaces as thousands separator: 3 000. */
export function formatCount(count) {
  return String(count).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}
