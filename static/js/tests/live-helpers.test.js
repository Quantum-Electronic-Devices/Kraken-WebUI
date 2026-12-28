import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { engineeringExponent, formatDuration, formatEngineering, notationExponent } from "../lib/format.js";
import { DEFAULT_CAPACITY, RingBuffer, TopicBuffer } from "../live/buffer.js";
import { NOT_IN_CONFIG, groupTopics, indexGraph, matchesFilter } from "../live/channels.js";
import { csvField, csvFilename, toCSV } from "../live/csv.js";
import {
  PALETTE,
  axisSize,
  groupCharts,
  incrementDecimals,
  joinSeries,
  nextColour,
  tickLabels,
  timeTickLabels,
} from "../live/plots.js";
import {
  computeStats,
  formatCount,
  formatLegend,
  formatStat,
  formatStd,
  statDecimals,
  statExponent,
} from "../live/stats.js";

import { AHEAD_TOLERANCE, plotWarning, unplottedReason } from "../live/unplotted.js";

const columns = (buffer) => buffer.range(-Infinity, Infinity);

describe("RingBuffer", () => {
  it("appends in order and wraps around at the capacity", () => {
    const buffer = new RingBuffer(3);
    assert.equal(buffer.newest, null);
    assert.equal(buffer.last(), null);
    for (const t of [1, 2, 3, 4, 5]) {
      assert.equal(buffer.push(t, t * 10), true);
    }
    assert.equal(buffer.length, 3);
    assert.deepEqual(columns(buffer), { timestamps: [3, 4, 5], values: [30, 40, 50] });
    assert.deepEqual(buffer.last(), { timestamp: 5, value: 50 });
    assert.equal(new RingBuffer().capacity, DEFAULT_CAPACITY);
  });

  it("stores null as NaN and returns null", () => {
    const buffer = new RingBuffer(4);
    buffer.push(1, null);
    buffer.push(2, NaN);
    assert.deepEqual(columns(buffer).values, [null, null]);
    assert.deepEqual(buffer.last(), { timestamp: 2, value: null });
  });

  it("ignores duplicates and merges out-of-order points", () => {
    const buffer = new RingBuffer(5);
    buffer.push(1, 1);
    buffer.push(3, 3);
    assert.equal(buffer.push(3, 99), false);
    assert.equal(buffer.push(2, 2), true);
    assert.deepEqual(columns(buffer), { timestamps: [1, 2, 3], values: [1, 2, 3] });
  });

  it("merges history columns by timestamp, buffered points win", () => {
    const buffer = new RingBuffer(10);
    buffer.push(5, 50);
    buffer.push(6, 60);
    const added = buffer.merge([1, 2, 2, 5, 7], [1, null, 2, 999, 70]);
    assert.equal(added, 3);
    assert.deepEqual(columns(buffer), { timestamps: [1, 2, 5, 6, 7], values: [1, null, 50, 60, 70] });
  });

  it("keeps the newest points when a merge exceeds the capacity", () => {
    const buffer = new RingBuffer(3);
    buffer.push(10, 10);
    buffer.merge([1, 2, 3, 4], [1, 2, 3, 4]);
    assert.deepEqual(columns(buffer).timestamps, [3, 4, 10]);
    buffer.push(11, 11); // still wraps correctly after the rewrite
    assert.deepEqual(columns(buffer).timestamps, [4, 10, 11]);
  });

  it("drops old points and returns ranges", () => {
    const buffer = new RingBuffer(4);
    for (const t of [1, 2, 3, 4, 5, 6]) {
      buffer.push(t, t);
    }
    assert.equal(buffer.lowerBound(4.5), 2);
    assert.deepEqual(buffer.range(4, 5), { timestamps: [4, 5], values: [4, 5] });
    assert.equal(buffer.dropBefore(5), 2);
    assert.deepEqual(columns(buffer).timestamps, [5, 6]);
    assert.equal(buffer.dropBefore(0), 0);
    assert.equal(buffer.dropBefore(100), 2);
    assert.equal(buffer.length, 0);
    assert.equal(buffer.newest, null);
  });
});

describe("TopicBuffer", () => {
  it("keeps one buffer per SID, so readings with the same timestamp do not collide", () => {
    const buffer = new TopicBuffer(10);
    assert.equal(new TopicBuffer().capacity, DEFAULT_CAPACITY);
    assert.deepEqual(buffer.sids, []);
    assert.equal(buffer.newest, null);
    assert.equal(buffer.last(), null);
    assert.deepEqual(buffer.range(0, -Infinity, Infinity), { timestamps: [], values: [] });
    for (const sid of [2, 0, 1]) {
      assert.equal(buffer.push(sid, 5, sid * 10), true);
    }
    assert.equal(buffer.push(1, 5, 99), false);
    buffer.push(1, 7, 17);
    assert.deepEqual(buffer.sids, [0, 1, 2]);
    assert.deepEqual(buffer.range(1, -Infinity, Infinity), { timestamps: [5, 7], values: [10, 17] });
    assert.deepEqual(buffer.range(2, 6, 8), { timestamps: [], values: [] });
    assert.equal(buffer.newest, 5); // the oldest newest point: a backfill since then misses no SID
    assert.deepEqual(buffer.last(), { timestamp: 7, value: 17 }); // the newest point of any SID
  });

  it("merges history columns by SID, without SIDs as SID 0", () => {
    const buffer = new TopicBuffer(10);
    assert.equal(buffer.merge([1, 1, 2, 2], [10, 11, 20, 21], [0, 1, 0, 1]), 4);
    assert.equal(buffer.merge([3, 4], [30, 40]), 2);
    assert.deepEqual(buffer.range(0, -Infinity, Infinity), { timestamps: [1, 2, 3, 4], values: [10, 20, 30, 40] });
    assert.deepEqual(buffer.range(1, -Infinity, Infinity), { timestamps: [1, 2], values: [11, 21] });
    assert.equal(buffer.newest, 2);
  });

  it("sorts history columns whose timestamps go back, e.g. after the clock of a sensor was set", () => {
    const buffer = new TopicBuffer(10);
    buffer.push(0, 4, 40);
    assert.equal(buffer.merge([5, 2, 3, 2, 1], [50, 20, 30, 21, 10], [0, 0, 0, 0, 0]), 4);
    assert.deepEqual(buffer.range(0, -Infinity, Infinity), {
      timestamps: [1, 2, 3, 4, 5],
      values: [10, 20, 30, 40, 50],
    });
    // The points are found by their timestamp
    assert.deepEqual(buffer.range(0, 2, 3), { timestamps: [2, 3], values: [20, 30] });
    assert.equal(buffer.dropBefore(3), 2);
  });

  it("drops old points of all SIDs; empty SIDs do not count for the newest point", () => {
    const buffer = new TopicBuffer(10);
    buffer.merge([1, 2, 1, 5], [1, 2, 1, 5], [0, 0, 1, 1]);
    assert.equal(buffer.dropBefore(3), 3);
    assert.deepEqual(buffer.sids, [0, 1]);
    assert.equal(buffer.newest, 5);
    assert.deepEqual(buffer.last(), { timestamp: 5, value: 5 });
    assert.equal(buffer.dropBefore(10), 1);
    assert.equal(buffer.newest, null);
    assert.equal(buffer.last(), null);
  });
});

describe("computeStats", () => {
  it("computes mean, sample std dev, min, max, ignoring nulls", () => {
    const stats = computeStats([2, 4, null, 4, 4, 5, 5, 7, 9]);
    assert.equal(stats.points, 9);
    assert.equal(stats.valid, 8);
    assert.equal(stats.last, 9);
    assert.equal(stats.mean, 5);
    assert.ok(Math.abs(stats.std - Math.sqrt(32 / 7)) < 1e-12);
    assert.equal(stats.min, 2);
    assert.equal(stats.max, 9);
  });

  it("is stable for a large offset", () => {
    const values = [9.999865, 9.999871, 9.999868, 9.999868];
    const stats = computeStats(values);
    assert.ok(Math.abs(stats.mean - 9.999868) < 1e-12);
    assert.ok(Math.abs(stats.std - 2.449489742783e-6) < 1e-12);
  });

  it("handles empty, single and NaN-terminated windows", () => {
    assert.deepEqual(computeStats([]), {
      points: 0,
      valid: 0,
      last: null,
      mean: null,
      std: null,
      min: null,
      max: null,
    });
    assert.deepEqual(computeStats([3]), { points: 1, valid: 1, last: 3, mean: 3, std: null, min: 3, max: 3 });
    const stats = computeStats([1, 3, null]);
    assert.equal(stats.last, null);
    assert.equal(stats.valid, 2);
    assert.equal(computeStats([Infinity, 1]).valid, 1);
    assert.equal(computeStats([1, -Infinity]).last, null);
  });
});

describe("statistics formatting", () => {
  it("chooses decimals that resolve the std dev", () => {
    assert.equal(statDecimals(null), null);
    assert.equal(statDecimals(0), null);
    assert.equal(statDecimals(0.071), 2);
    assert.equal(statDecimals(0.38), 1);
    assert.equal(statDecimals(1.2e-6), 6);
    assert.equal(statDecimals(250), 0);
    assert.equal(statDecimals(1e-20), 12);
  });

  it("formats values, std devs and counts", () => {
    assert.equal(formatStat(null, 0.071), "–");
    assert.equal(formatStat(22.333, 0.071), "22.33");
    assert.equal(formatStat(22.3333333, null), "22.3333");
    assert.equal(formatStd(null), "–");
    assert.equal(formatStd(0), "0");
    assert.equal(formatStd(0.0712), "0.071");
    assert.equal(formatStd(1.23e-6), "1.2e-6");
    assert.equal(formatStd(1e-6), "1e-6");
    // Engineering notation from 1000 up and from 0.001 down, like the plots
    assert.equal(formatStd(1.4e-5), "14e-6");
    assert.equal(formatStd(0.00099999), "1e-3");
    assert.equal(formatStd(1530), "1.5e3");
    assert.equal(formatStd(999.7), "1e3");
    assert.equal(formatStd(0.29), "0.29");
    // The values of a row share the exponent of the largest one; the decimals resolve the same step
    const pressure = { last: 1013.7, mean: 1013.62, min: 1013.1, max: 1014.0 };
    assert.equal(statExponent(pressure), 3);
    assert.equal(formatStat(1013.62, 0.29, 3), "1.0136e3");
    assert.equal(formatStat(1013.62, null, 3), "1.01362e3");
    const leakage = { last: 0.000244, mean: 0.00025, min: null, max: 0.00028 };
    assert.equal(statExponent(leakage), -6);
    assert.equal(formatStat(0.000244, 1.4e-5, -6), "244e-6");
    assert.equal(formatStat(0.0002444, 1.2e-8, -6), "244.40e-6");
    assert.equal(formatStat(0, 0.071, -6), "0");
    assert.equal(statExponent({ last: 22.4, mean: 22.3, min: 22.1, max: 22.5 }), 0);
    assert.equal(statExponent({ last: null, mean: null, min: null, max: null }), 0);
    assert.equal(formatStat(22.333, 0.071, 0), "22.33");
    assert.equal(formatStat(22.333, 0, 0), "22.333");
    // A standard deviation larger than the unit of the exponent: no decimals
    assert.equal(formatStat(383376161637615, 2.8e13, 12), "383e12");
    // The legend of the plots: the decimals of the statistics row, with the unit
    assert.equal(formatLegend(22.4117, "°C", { std: 0.071, exponent: 0 }), "22.41 °C");
    assert.equal(formatLegend(22.4117, "", { std: 0.071, exponent: 0 }), "22.41");
    assert.equal(formatLegend(1013.6248, "hPa", { std: 0.29, exponent: 3 }), "1.0136e3 hPa");
    assert.equal(formatLegend(0.0002444, "A", { std: 1.2e-8, exponent: -6 }), "244.40e-6 A");
    // Without a std dev (fewer than 2 points, all values equal) 6 significant digits, as formatEngineering()
    assert.equal(formatLegend(22.4117432, "°C", undefined), "22.4117 °C");
    assert.equal(formatLegend(22.4117432, "°C", { std: null, exponent: 0 }), "22.4117 °C");
    assert.equal(formatLegend(22.4117432, "°C", { std: 0, exponent: 0 }), "22.4117 °C");
    assert.equal(formatLegend(1013.62478, "hPa", { std: null, exponent: 3 }), "1.01362e3 hPa");
    for (const value of [null, undefined, NaN, Infinity, -Infinity]) {
      assert.equal(formatLegend(value, "°C", { std: 0.071, exponent: 0 }), "–", String(value));
    }
    assert.equal(formatCount(300), "300");
    assert.equal(formatCount(3000), "3 000");
    assert.equal(formatCount(1234567), "1 234 567");
  });
});

describe("CSV export", () => {
  it("quotes every text, but not numbers", () => {
    assert.equal(csvField(null), "");
    assert.equal(csvField(undefined), "");
    assert.equal(csvField(1.5), "1.5");
    assert.equal(csvField(-0.25), "-0.25");
    assert.equal(csvField("V"), '"V"');
    assert.equal(csvField(""), '""');
    // A text that a spreadsheet would run as a formula gets a leading '
    for (const text of ["=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx", '=HYPERLINK("x")']) {
      assert.equal(csvField(text), `"'${text.replaceAll('"', '""')}"`, text);
    }
    // Only at the start, and not for numbers
    assert.equal(csvField("a=1"), '"a=1"');
    assert.equal(csvField(" =1"), '" =1"');
    assert.equal(csvField(-1), "-1");
    assert.equal(csvField('a,"b"'), '"a,""b"""');
    assert.equal(csvField("a\nb"), '"a\nb"');
  });

  it("writes rows sorted by timestamp", () => {
    const csv = toCSV([
      { topic: "a", sid: 0, unit: "V", timestamps: [1, 3], values: [1.5, null] },
      { topic: "b,c", sid: null, unit: "°C", timestamps: [2], values: [20] },
      { topic: "a", sid: 1, unit: "V", timestamps: [1], values: [2.5] },
    ]);
    assert.equal(
      csv,
      "timestamp,topic,sid,value,unit\r\n" +
        '"1970-01-01T00:00:01.000Z","a",0,1.5,"V"\r\n' +
        '"1970-01-01T00:00:01.000Z","a",1,2.5,"V"\r\n' +
        '"1970-01-01T00:00:02.000Z","b,c",,20,"°C"\r\n' +
        '"1970-01-01T00:00:03.000Z","a",0,,"V"\r\n',
    );
    assert.equal(toCSV([]), "timestamp,topic,sid,value,unit\r\n");
  });

  it("leaves out the rows whose timestamp is beyond the dates of JavaScript", () => {
    assert.equal(
      toCSV([{ topic: "a", sid: 0, unit: "V", timestamps: [1, 1e300, -1e300], values: [1.5, 2, 3] }]),
      'timestamp,topic,sid,value,unit\r\n"1970-01-01T00:00:01.000Z","a",0,1.5,"V"\r\n',
    );
  });

  it("names the file after the local time", () => {
    assert.equal(csvFilename(new Date(2026, 11, 2, 9, 4, 5)), "kraken-live-20261202-090405.csv");
  });
});

describe("plot helpers", () => {
  it("assigns free palette colours, then cycles", () => {
    assert.equal(nextColour([]), "#ff2d21");
    assert.equal(nextColour(["#ff2d21"]), "#ffffff");
    assert.equal(nextColour(["#ffffff"]), "#ff2d21");
    assert.equal(nextColour([...PALETTE]), PALETTE[0]);
    assert.equal(nextColour([...PALETTE, "x"]), PALETTE[1]);
  });

  it("groups topics by unit, two units per chart", () => {
    const units = { a: "°C", b: "%", c: "°C", d: "V", e: null };
    const charts = groupCharts(["a", "b", "c", "d", "e"], (t) => units[t]);
    assert.deepEqual(charts, [
      { units: ["°C", "%"], topics: ["a", "b", "c"] },
      { units: ["V", null], topics: ["d", "e"] },
    ]);
    assert.deepEqual(
      groupCharts(["a", "d"], (t) => units[t], 1),
      [
        { units: ["°C"], topics: ["a"] },
        { units: ["V"], topics: ["d"] },
      ],
    );
    assert.deepEqual(
      groupCharts([], (t) => t),
      [],
    );
  });

  it("aligns series with undefined for missing and null for NaN", () => {
    const data = joinSeries([
      { timestamps: [1, 3], values: [10, null] },
      { timestamps: [2, 3], values: [20, 30] },
    ]);
    assert.deepEqual(data, [
      [1, 2, 3],
      [10, undefined, null],
      [undefined, 20, 30],
    ]);
    assert.deepEqual(joinSeries([]), [[]]);
  });

  it("formats tick labels", () => {
    assert.equal(incrementDecimals(1), 0);
    assert.equal(incrementDecimals(0.25), 2);
    assert.equal(incrementDecimals(1e-7), 7);
    assert.equal(incrementDecimals(1e-15), 12);
    assert.deepEqual(tickLabels([22, 22.2, 22.4]), ["22.0", "22.2", "22.4"]);
    assert.deepEqual(tickLabels([-0.1, 0, 0.1]), ["-0.1", "0.0", "0.1"]);
    assert.deepEqual(tickLabels([1.23456789]), ["1.23457"]);
    assert.deepEqual(tickLabels([5, 5]), ["5", "5"]);
    // A tiny range shows the values themselves, with the decimals its steps need
    assert.deepEqual(tickLabels([9.999865, 9.99987, 9.999875]), ["9.999865", "9.999870", "9.999875"]);
    assert.deepEqual(tickLabels([-1e-13, 1]), ["0", "1"]);
  });

  it("uses engineering notation from 1000 up and from 0.001 down", () => {
    assert.equal(engineeringExponent(0), 0);
    // Not finite: no exponent, and the value shows as "–"
    assert.equal(engineeringExponent(Infinity), Infinity);
    assert.equal(engineeringExponent(-Infinity), Infinity);
    assert.ok(Number.isNaN(engineeringExponent(NaN)));
    assert.equal(notationExponent(Infinity), 0);
    assert.equal(notationExponent(-Infinity), 0);
    assert.equal(notationExponent(NaN), 0);
    assert.equal(formatEngineering(Infinity, "V"), "–");
    assert.equal(formatEngineering(-Infinity, "V"), "–");
    assert.equal(formatEngineering(NaN, "V"), "–");
    // Negative values: the exponent of their magnitude
    assert.equal(engineeringExponent(-1500), 3);
    assert.equal(engineeringExponent(-0.00025), -6);
    assert.equal(notationExponent(-1500), 3);
    assert.equal(engineeringExponent(999.9), 0);
    assert.equal(engineeringExponent(0.0011), 0);
    assert.equal(engineeringExponent(1000), 3);
    assert.equal(engineeringExponent(0.001), -3);
    assert.equal(engineeringExponent(1013.25), 3);
    assert.equal(engineeringExponent(2.5e-7), -9);
    assert.equal(engineeringExponent(1e15), 15);
    assert.equal(engineeringExponent(1e-15), -15);
    // Every power of ten
    for (let exponent = -30; exponent <= 30; exponent += 3) {
      assert.equal(engineeringExponent(10 ** exponent), Math.abs(exponent) < 3 ? 0 : exponent);
    }
    // The ticks share the exponent of the largest one; zero stays "0"
    assert.deepEqual(tickLabels([0, 500, 1000, 1500]), ["0.0", "0.5e3", "1.0e3", "1.5e3"]);
    assert.deepEqual(tickLabels([-2000, 0, 2000]), ["-2e3", "0", "2e3"]);
    assert.deepEqual(tickLabels([0.0002, 0.0004, 0.0006]), ["200e-6", "400e-6", "600e-6"]);
    assert.deepEqual(tickLabels([1012.5, 1013, 1013.5]), ["1.0125e3", "1.0130e3", "1.0135e3"]);
    assert.deepEqual(tickLabels([20, 40, 60]), ["20", "40", "60"]);
    assert.deepEqual(tickLabels([1500]), ["1.5e3"]);
    // The legend
    assert.equal(formatEngineering(1013.25, "hPa"), "1.01325e3 hPa");
    assert.equal(formatEngineering(-0.00025, "A"), "-250e-6 A");
    assert.equal(formatEngineering(999999.9, "Hz"), "1e6 Hz");
    assert.equal(formatEngineering(22.41, "°C"), "22.41 °C");
    assert.equal(formatEngineering(0, "V"), "0 V");
    assert.equal(formatEngineering(null, "V"), "–");
    assert.equal(formatEngineering(1500), "1.5e3");
  });

  it("sizes value axes and formats time ticks", () => {
    assert.equal(axisSize(null), 36);
    assert.equal(axisSize([]), 36);
    assert.equal(axisSize(["1013.75", "1"]), 65);
    const t = new Date(2026, 11, 2, 11, 4, 5).getTime() / 1000;
    assert.deepEqual(timeTickLabels([t, t + 30]), ["11:04:05", "11:04:35"]);
    assert.deepEqual(timeTickLabels([t, t + 60]), ["11:04", "11:05"]);
    assert.deepEqual(timeTickLabels([t]), ["11:04"]);
  });
});

describe("channel grouping", () => {
  const graph = {
    nodes: [
      { id: "sensor:b", kind: "sensor", label: "DMM", enabled: true },
      { id: "sensor:a", kind: "sensor", label: "Humidity bricklet", enabled: true },
      { id: "sensor:c", kind: "sensor", label: "PID", enabled: false },
      { id: "channel:v", kind: "channel", label: "v", enabled: true, data: { topic: "lab/v" } },
      { id: "channel:t", kind: "channel", label: "t", enabled: true, data: { topic: "lab/t" } },
      { id: "channel:h", kind: "channel", label: "h", enabled: true, data: { topic: "lab/h" } },
      { id: "channel:p", kind: "channel", label: "p", enabled: false, data: { topic: "lab/p" } },
      { id: "channel:x", kind: "channel", label: "x", enabled: true, data: { topic: "lab/x", unit: "V" } },
    ],
    edges: [
      { source: "sensor:b", target: "channel:v", kind: "publishes" },
      { source: "sensor:a", target: "channel:t", kind: "publishes" },
      { source: "sensor:a", target: "channel:h", kind: "publishes" },
      { source: "sensor:c", target: "channel:p", kind: "publishes" },
      { source: "sensor:b", target: "channel:p", kind: "publishes" },
      { source: "host:1", target: "sensor:a", kind: "connects" },
    ],
  };

  it("indexes the channels of the graph", () => {
    const index = indexGraph(graph);
    assert.deepEqual(index.get("lab/p"), { group: "PID", enabled: false, inConfig: true, unit: null, uuids: [] });
    assert.deepEqual(index.get("lab/x"), {
      group: NOT_IN_CONFIG,
      enabled: true,
      inConfig: true,
      unit: "V",
      uuids: [],
    });
    assert.equal(indexGraph(null).size, 0);
  });

  it("files a conflicting topic under the first publisher of the server, not of the edges", () => {
    const publishers = (...ids) => ids.map((id) => ({ sensor: id, node: `sensor:${id}`, sid: null }));
    const conflict = {
      nodes: [
        { id: "sensor:z", kind: "sensor", label: "Sensor 10", enabled: true },
        { id: "sensor:y", kind: "sensor", label: "sensor 2", enabled: true },
        { id: "channel:c", kind: "channel", enabled: true, data: { topic: "lab/c", publishers: publishers("y", "z") } },
        { id: "channel:e", kind: "channel", enabled: true, data: { topic: "lab/e", publishers: [] } },
        { id: "channel:o", kind: "channel", enabled: true, data: { topic: "lab/o", publishers: publishers("gone") } },
      ],
      // The edges follow their ids (uuids), here the other publisher first
      edges: [
        { source: "sensor:z", target: "channel:c", kind: "publishes" },
        { source: "sensor:y", target: "channel:c", kind: "publishes" },
        { source: "sensor:z", target: "channel:e", kind: "publishes" },
        { source: "sensor:z", target: "channel:o", kind: "publishes" },
      ],
    };
    const index = indexGraph(conflict);
    assert.equal(index.get("lab/c").group, "sensor 2");
    assert.deepEqual(index.get("lab/c").uuids, ["y", "z"]);
    // Without a known first publisher, the first edge
    assert.equal(index.get("lab/e").group, "Sensor 10");
    assert.equal(index.get("lab/o").group, "Sensor 10");
  });

  it("groups topics by label in natural order, unknown topics last", () => {
    const groups = groupTopics(["lab/t", "lab/h", "lab/v", "zzz", "lab/x", "lab/t", "lab/p"], indexGraph(graph));
    assert.deepEqual(groups, [
      { label: "DMM", topics: ["lab/v"] },
      { label: "Humidity bricklet", topics: ["lab/h", "lab/t"] },
      { label: "PID", topics: ["lab/p"] },
      { label: NOT_IN_CONFIG, topics: ["lab/x", "zzz"] },
    ]);
    assert.deepEqual(groupTopics([], new Map()), []);
  });

  it("sorts the groups by label, not in the order of the graph", () => {
    const sensor = (id, label) => ({ id: `sensor:${id}`, kind: "sensor", label, enabled: true });
    const channel = (id, topic) => ({ id: `channel:${id}`, kind: "channel", enabled: true, data: { topic } });
    const unsorted = {
      // The channels come in the order of their topics, so the groups would follow the first topic of each
      nodes: [
        sensor("h", "Humidity bricklet"),
        sensor("t10", "temperature bricklet 10"),
        sensor("t2", "Temperature bricklet 2"),
        sensor("b", "barometer bricklet"),
        channel("a", "a/humidity"),
        channel("b", "b/temperature"),
        channel("c", "c/temperature"),
        channel("d", "d/pressure"),
      ],
      edges: [
        { source: "sensor:h", target: "channel:a", kind: "publishes" },
        { source: "sensor:t10", target: "channel:b", kind: "publishes" },
        { source: "sensor:t2", target: "channel:c", kind: "publishes" },
        { source: "sensor:b", target: "channel:d", kind: "publishes" },
      ],
    };
    const groups = groupTopics(
      ["d/pressure", "c/temperature", "b/temperature", "a/humidity", "zzz"],
      indexGraph(unsorted),
    );
    assert.deepEqual(
      groups.map((group) => group.label),
      ["barometer bricklet", "Humidity bricklet", "Temperature bricklet 2", "temperature bricklet 10", NOT_IN_CONFIG],
    );
  });

  it("sorts the topics of a group in natural order, ties by the topic", () => {
    const groups = groupTopics(["west/pid10", "west/PID3", "west/pid2", "west/PID2", "west/pid1"], new Map());
    assert.deepEqual(groups, [
      { label: NOT_IN_CONFIG, topics: ["west/pid1", "west/PID2", "west/pid2", "west/PID3", "west/pid10"] },
    ]);
  });

  it("filters by topic or group, case-insensitively", () => {
    assert.equal(matchesFilter("lab1/Temp", "DMM", ""), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", " temp "), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", "dmm"), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", "volt"), false);
    const uuids = ["0d2f6f7e-8a5b-4b8e-b0c1-7f3e2d1c9a01", undefined];
    assert.equal(matchesFilter("lab1/Temp", "DMM", " 0D2F6F7E-8a5b ", uuids), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", "0d2f6f7f", uuids), false);
    // Too short for a part of a UUID
    assert.equal(matchesFilter("lab1/Temp", "DMM", "0d", uuids), false);
  });
});

describe("unplotted channels", () => {
  it("formats durations rounded down", () => {
    assert.equal(formatDuration(0.4), "0 s");
    assert.equal(formatDuration(59.9), "59 s");
    assert.equal(formatDuration(60), "1 min");
    assert.equal(formatDuration(3599), "59 min");
    assert.equal(formatDuration(7200), "2 h");
    assert.equal(formatDuration(5 * 86400 + 1), "5 d");
  });

  it("tells why a channel without a point in the window is not plotted", () => {
    const start = 1000;
    const clock = 1300;
    assert.equal(unplottedReason(null, start, clock), "no values received");
    assert.equal(unplottedReason(1342.5, start, clock), "timestamps 42 s ahead of the server clock");
    assert.equal(unplottedReason(clock + 86400, start, clock), "timestamps 1 d ahead of the server clock");
    assert.equal(unplottedReason(820, start, clock), "newest value 3 min older than the window");
    // Plotted with the next redraw: no warning that would only flash
    assert.equal(unplottedReason(clock + AHEAD_TOLERANCE / 2, start, clock), null);
    assert.equal(unplottedReason(1200, start, clock), null);
    // A channel with points in the window: only values ahead of it are missing
    assert.equal(unplottedReason(820, -Infinity, clock), null);
    assert.equal(unplottedReason(1342.5, -Infinity, clock), "timestamps 42 s ahead of the server clock");
  });

  it("shows the warning sign with its text only while there are messages", () => {
    const { el, show } = plotWarning();
    assert.equal(el.hidden, true);
    show(["lab/a: no values received", "lab/b: no values received"]);
    assert.equal(el.hidden, false);
    assert.equal(
      el.getAttribute("aria-label"),
      "Values not plotted: lab/a: no values received; lab/b: no values received",
    );
    assert.equal(el.querySelector(".live-tooltip").children.length, 3);
    show([]);
    assert.equal(el.hidden, true);
  });
});
