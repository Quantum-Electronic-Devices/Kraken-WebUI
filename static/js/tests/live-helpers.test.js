import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { DEFAULT_CAPACITY, RingBuffer } from "../live/buffer.js";
import { NOT_IN_CONFIG, defaultSelection, groupTopics, indexGraph, matchesFilter } from "../live/channels.js";
import { csvField, csvFilename, toCSV } from "../live/csv.js";
import {
  PALETTE,
  axisOffset,
  axisSize,
  groupCharts,
  incrementDecimals,
  joinSeries,
  nextColour,
  offsetNote,
  tickLabels,
  timeTickLabels,
} from "../live/plots.js";
import { computeStats, formatCount, formatStat, formatStd, statDecimals } from "../live/stats.js";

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
    assert.equal(formatStat(null, 2), "–");
    assert.equal(formatStat(22.333, 2), "22.33");
    assert.equal(formatStat(22.3333333, null), "22.3333");
    assert.equal(formatStd(null), "–");
    assert.equal(formatStd(0), "0");
    assert.equal(formatStd(0.0712), "0.071");
    assert.equal(formatStd(1.23e-6), "1.2e-6");
    assert.equal(formatStd(1e-6), "1e-6");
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
      { topic: "a", unit: "V", timestamps: [1, 3], values: [1.5, null] },
      { topic: "b,c", unit: "°C", timestamps: [2], values: [20] },
    ]);
    assert.equal(
      csv,
      "timestamp,topic,value,unit\r\n" +
        '"1970-01-01T00:00:01.000Z","a",1.5,"V"\r\n' +
        '"1970-01-01T00:00:02.000Z","b,c",20,"°C"\r\n' +
        '"1970-01-01T00:00:03.000Z","a",,"V"\r\n',
    );
    assert.equal(toCSV([]), "timestamp,topic,value,unit\r\n");
    // A finite timestamp beyond the dates of JavaScript has no ISO 8601 form: the row is kept without it
    assert.equal(
      toCSV([{ topic: "a", unit: "V", timestamps: [1, 1e300], values: [1.5, 2] }]),
      'timestamp,topic,value,unit\r\n"1970-01-01T00:00:01.000Z","a",1.5,"V"\r\n,"a",2,"V"\r\n',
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
    assert.deepEqual(PALETTE.slice(0, 3), ["#ff2d21", "#ffffff", "#ffbc40"]);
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

  it("detects axes that need an offset", () => {
    assert.equal(axisOffset(null, 1), null);
    assert.equal(axisOffset(0, Infinity), null);
    assert.equal(axisOffset(1, 1), null);
    assert.equal(axisOffset(22.0, 22.6), null);
    assert.equal(axisOffset(-1e-6, 1e-6), null);
    const info = axisOffset(9.999865, 9.999871);
    assert.ok(Math.abs(info.offset - 10) < 1e-12);
    assert.equal(info.exponent, -6);
    assert.equal(info.prefix, "µ");
    assert.equal(offsetNote(info, "V"), "offset 10 V · µV scale");
    assert.equal(offsetNote(info, ""), "offset 10 · ×1e-6 scale");
    const big = axisOffset(1e6 - 3, 1e6 + 3);
    assert.equal(big.exponent, 0);
    assert.equal(offsetNote(big, "Hz"), "offset 1000000 Hz · Hz scale");
    assert.equal(axisOffset(1 - 1e-15, 1 + 1e-15).exponent, -12);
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
    const info = { offset: 10, factor: 1e-6 };
    assert.deepEqual(tickLabels([9.99987, 9.99988, 10], info), ["-130", "-120", "0"]);
    assert.deepEqual(tickLabels([-1e-13, 1], null), ["0", "1"]);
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
      { id: "channel:x", kind: "channel", label: "x", enabled: true, data: { topic: "lab/x" } },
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
    assert.deepEqual(index.get("lab/p"), { group: "PID", enabled: false, inConfig: true });
    assert.deepEqual(index.get("lab/x"), { group: NOT_IN_CONFIG, enabled: true, inConfig: true });
    assert.equal(indexGraph(null).size, 0);
  });

  it("groups topics in graph order, unknown topics last", () => {
    const groups = groupTopics(["lab/t", "lab/h", "lab/v", "zzz", "lab/x", "lab/t", "lab/p"], indexGraph(graph));
    assert.deepEqual(groups, [
      { label: "DMM", topics: ["lab/v"] },
      { label: "Humidity bricklet", topics: ["lab/h", "lab/t"] },
      { label: "PID", topics: ["lab/p"] },
      { label: NOT_IN_CONFIG, topics: ["lab/x", "zzz"] },
    ]);
    assert.deepEqual(groupTopics([], new Map()), []);
  });

  it("selects up to three enabled channels with data", () => {
    const groups = [
      { label: "A", topics: ["a", "b", "c"] },
      { label: "B", topics: ["d", "e"] },
    ];
    const noUnit = () => null;
    const selection = defaultSelection(
      groups,
      (t) => t !== "b",
      (t) => t !== "c",
      noUnit,
    );
    assert.deepEqual(selection, ["a", "d", "e"]);
    assert.deepEqual(
      defaultSelection(
        groups,
        () => true,
        () => true,
        noUnit,
        1,
      ),
      ["a"],
    );
    assert.deepEqual(
      defaultSelection(
        groups,
        () => true,
        () => true,
        () => undefined,
      ),
      ["a", "b", "c"],
    );
    assert.deepEqual(
      defaultSelection(
        [],
        () => true,
        () => true,
        noUnit,
      ),
      [],
    );
  });

  it("pairs compatible units in the default selection", () => {
    const units = { v: "V", t1: "°C", h: "%", t2: "°C", p: "hPa", t3: "°C", h2: "%" };
    const unitOf = (t) => units[t];
    const all = () => true;
    const groups = (...topics) => [{ label: "G", topics }];
    // The most frequent unit first, in sidebar order
    assert.deepEqual(defaultSelection(groups("v", "t1", "h", "t2", "p", "t3"), all, all, unitOf), ["t1", "t2", "t3"]);
    // Then a second unit for the right axis of the same chart (the more frequent one wins over the first one seen)
    assert.deepEqual(defaultSelection(groups("v", "t1", "h", "t2", "h2"), all, all, unitOf), ["t1", "t2", "h"]);
    assert.deepEqual(defaultSelection(groups("v", "t1", "p", "t2"), all, all, unitOf), ["t1", "t2", "v"]);
    // Ties keep the sidebar order of the units
    assert.deepEqual(defaultSelection(groups("v", "t1", "h", "p"), all, all, unitOf), ["v", "t1", "h"]);
    // Disabled channels and channels without data are skipped
    assert.deepEqual(
      defaultSelection(
        groups("t1", "t2", "t3", "v"),
        (t) => t !== "t2",
        (t) => t !== "t3",
        unitOf,
      ),
      ["t1", "v"],
    );
    // Deterministic
    assert.deepEqual(
      defaultSelection(groups("h", "t1", "h2", "t2"), all, all, unitOf),
      defaultSelection(groups("h", "t1", "h2", "t2"), all, all, unitOf),
    );
    assert.deepEqual(defaultSelection(groups("h", "t1", "h2", "t2"), all, all, unitOf), ["h", "h2", "t1"]);
  });

  it("filters by topic or group, case-insensitively", () => {
    assert.equal(matchesFilter("lab1/Temp", "DMM", ""), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", " temp "), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", "dmm"), true);
    assert.equal(matchesFilter("lab1/Temp", "DMM", "volt"), false);
  });
});
