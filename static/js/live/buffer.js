/**
 * Bounded, time-ordered ring buffer of the data points of one channel.
 *
 * Timestamps are Unix seconds. Values are stored in a Float64Array; null (NaN, overloads) is stored as NaN and
 * returned as null, which uPlot draws as a gap. Points are kept sorted by timestamp and unique per timestamp: a point
 * with a timestamp that is already buffered is ignored, so overlapping history and stream data never duplicate.
 */

export const DEFAULT_CAPACITY = 20000;

export class RingBuffer {
  constructor(capacity = DEFAULT_CAPACITY) {
    this.capacity = capacity;
    this.ts = new Float64Array(capacity);
    this.vs = new Float64Array(capacity);
    this.start = 0;
    this.length = 0;
  }

  #index(i) {
    return (this.start + i) % this.capacity;
  }

  /** The timestamp of the i-th oldest point. */
  timestampAt(i) {
    return this.ts[this.#index(i)];
  }

  /** The value of the i-th oldest point, null for NaN. */
  valueAt(i) {
    const value = this.vs[this.#index(i)];
    return Number.isNaN(value) ? null : value;
  }

  /** The timestamp of the newest point, or null if empty. */
  get newest() {
    return this.length ? this.timestampAt(this.length - 1) : null;
  }

  /** The newest point {timestamp, value}, or null if empty. */
  last() {
    return this.length ? { timestamp: this.newest, value: this.valueAt(this.length - 1) } : null;
  }

  /** Append a point. Out-of-order points are merged; duplicates are ignored. Returns true if the point was added. */
  push(timestamp, value) {
    const newest = this.newest;
    if (newest !== null && timestamp <= newest) {
      return this.merge([timestamp], [value]) > 0;
    }
    const slot = this.#index(this.length);
    this.ts[slot] = timestamp;
    this.vs[slot] = value === null ? NaN : value;
    if (this.length === this.capacity) {
      this.start = (this.start + 1) % this.capacity;
    } else {
      this.length += 1;
    }
    return true;
  }

  /**
   * Merge sorted columns (e.g. a history response) into the buffer. Already buffered timestamps win. If the result
   * exceeds the capacity, the oldest points are dropped. Returns the number of points added.
   */
  merge(timestamps, values) {
    const outTs = [];
    const outVs = [];
    let i = 0;
    let j = 0;
    let added = 0;
    while (i < this.length || j < timestamps.length) {
      const a = i < this.length ? this.timestampAt(i) : Infinity;
      const b = j < timestamps.length ? timestamps[j] : Infinity;
      if (a <= b) {
        outTs.push(a);
        outVs.push(this.vs[this.#index(i)]);
        i += 1;
        j += a === b ? 1 : 0;
      } else if (outTs.length && outTs[outTs.length - 1] === b) {
        j += 1; // duplicate within the new columns
      } else {
        outTs.push(b);
        outVs.push(values[j] === null ? NaN : values[j]);
        added += 1;
        j += 1;
      }
    }
    const skip = Math.max(0, outTs.length - this.capacity);
    this.ts.set(outTs.slice(skip));
    this.vs.set(outVs.slice(skip));
    this.start = 0;
    this.length = outTs.length - skip;
    return added;
  }

  /** The index of the first point with a timestamp >= t. */
  lowerBound(t) {
    let lo = 0;
    let hi = this.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.timestampAt(mid) < t) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  /** Drop all points older than t. Returns the number of dropped points. */
  dropBefore(t) {
    const count = this.lowerBound(t);
    this.start = this.#index(count);
    this.length -= count;
    return count;
  }

  /** The points with from <= timestamp <= to as columns {timestamps, values}. */
  range(from, to) {
    const timestamps = [];
    const values = [];
    for (let i = this.lowerBound(from); i < this.length && this.timestampAt(i) <= to; i++) {
      timestamps.push(this.timestampAt(i));
      values.push(this.valueAt(i));
    }
    return { timestamps, values };
  }
}
