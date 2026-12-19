import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { TOOLTIP_GAP, nearestRow, tooltipPlugin, tooltipPosition } from "../live/tooltip.js";

const BOUNDS = { left: -40, top: 0, right: 560, bottom: 300 };

describe("tooltipPosition", () => {
  it("puts the box right of and below the pointer", () => {
    assert.deepEqual(tooltipPosition({ left: 100, top: 50, boxWidth: 200, boxHeight: 100, bounds: BOUNDS }), {
      left: 100 + TOOLTIP_GAP,
      top: 50 + TOOLTIP_GAP,
    });
    // Just fits
    assert.deepEqual(tooltipPosition({ left: 348, top: 188, boxWidth: 200, boxHeight: 100, bounds: BOUNDS }), {
      left: 360,
      top: 200,
    });
  });

  it("flips the box to the left and up near the right and bottom edges", () => {
    assert.deepEqual(tooltipPosition({ left: 500, top: 250, boxWidth: 200, boxHeight: 100, bounds: BOUNDS }), {
      left: 288,
      top: 138,
    });
    // The left bound may be left of the plot area (the axis)
    assert.deepEqual(tooltipPosition({ left: 300, top: 250, boxWidth: 300, boxHeight: 100, bounds: BOUNDS, gap: 20 }), {
      left: -20,
      top: 130,
    });
  });

  it("keeps a box that fits on neither side within the bounds", () => {
    // Too wide for both sides: as far right as possible
    assert.deepEqual(tooltipPosition({ left: 300, top: 150, boxWidth: 400, boxHeight: 200, bounds: BOUNDS }), {
      left: 160,
      top: 100,
    });
    // Too tall for both sides of a pointer near the top: right below the pointer still fits
    assert.deepEqual(tooltipPosition({ left: 10, top: 5, boxWidth: 100, boxHeight: 280, bounds: BOUNDS }), {
      left: 22,
      top: 17,
    });
    // Larger than the bounds: at their top left
    assert.deepEqual(tooltipPosition({ left: 300, top: 150, boxWidth: 700, boxHeight: 400, bounds: BOUNDS }), {
      left: -40,
      top: 0,
    });
  });
});

describe("nearestRow", () => {
  it("finds the position nearest to the pointer and ignores lines without one", () => {
    assert.equal(nearestRow(50, [10, 45, 70]), 1);
    assert.equal(nearestRow(50, [null, 90, 20]), 2);
    assert.equal(nearestRow(50, [40, 60]), 0); // a tie: the first
    assert.equal(nearestRow(50, [null, null]), -1);
    assert.equal(nearestRow(50, []), -1);
  });
});

const LINES = [
  { label: "lab/temperature", colour: "#ff2d21", format: (v) => (v === null ? "–" : `${v} °C`) },
  { label: "lab/setpoint", colour: "#ffffff", format: (v) => (v === null ? "–" : `${v} °C`) },
  { label: "lab/humidity", colour: "#ffbc40", format: (v) => (v === null ? "–" : `${v} %`) },
];

/** A minimal double of uPlot: its plot area 400 x 200 px at (50, 10) of the chart (500 x 300 px). */
function fakePlot() {
  const doc = globalThis.document;
  const root = doc.createElement("div");
  const over = doc.createElement("div");
  root.append(over);
  root.getBoundingClientRect = () => ({ left: 0, top: 0, right: 500, bottom: 300 });
  over.getBoundingClientRect = () => ({ left: 50, top: 10, right: 450, bottom: 210 });
  const u = {
    root,
    over,
    data: [
      [100, 101, 102],
      [20, 21, null],
      [23, undefined, 23],
      [40, 41, 42],
    ],
    series: [{}, { scale: "y0", show: true }, { scale: "y0", show: true }, { scale: "y1", show: true }],
    // y0: 0..50 °C, y1: 0..100 % over 200 px
    valToPos: (v, scale) => 200 - (v / (scale === "y0" ? 50 : 100)) * 200,
    cursor: { idx: null, idxs: [null, null, null, null], left: -10, top: -10 },
    cursorCalls: [],
    setCursor(position) {
      this.cursorCalls.push(position);
    },
  };
  return u;
}

function setup() {
  const plugin = tooltipPlugin({ lines: LINES, time: (x) => `t=${x}` });
  const u = fakePlot();
  plugin.hooks.init(u);
  const box = u.over.querySelector(".live-tooltip");
  Object.defineProperty(box, "offsetWidth", { value: 180 });
  Object.defineProperty(box, "offsetHeight", { value: 90 });
  const move = (cursor) => {
    Object.assign(u.cursor, cursor);
    plugin.hooks.setCursor(u);
  };
  const rows = () =>
    [...box.querySelectorAll(".live-tooltip__row")].map((row) => ({
      text: [...row.children]
        .slice(1)
        .map((el) => el.textContent)
        .join("|"),
      hidden: row.hidden,
      nearest: row.classList.contains("live-tooltip__row--nearest"),
    }));
  return { u, box, move, rows };
}

describe("tooltipPlugin", () => {
  it("adds a hidden tooltip to the plot area, hidden from assistive technology", () => {
    const { box, rows } = setup();
    assert.equal(box.hidden, true);
    assert.equal(box.getAttribute("aria-hidden"), "true");
    assert.deepEqual(
      rows().map((row) => row.text),
      ["lab/temperature|", "lab/setpoint|", "lab/humidity|"],
    );
    const swatches = [...box.querySelectorAll(".live-swatch")].map((el) => el.style.background);
    assert.deepEqual(swatches, ["rgb(255, 45, 33)", "rgb(255, 255, 255)", "rgb(255, 188, 64)"]);
  });

  it("shows the time and the value of each line at the cursor, the line nearest to the pointer highlighted", () => {
    const { box, move, rows } = setup();
    // The pointer at y = 115 px: temperature 21 °C at 116 px is nearest, humidity 41 % at 118 px
    move({ idx: 1, idxs: [1, 1, 0, 1], left: 100, top: 115 });
    assert.equal(box.hidden, false);
    assert.equal(box.querySelector(".live-tooltip__time").textContent, "t=101");
    assert.deepEqual(rows(), [
      { text: "lab/temperature|21 °C", hidden: false, nearest: true },
      { text: "lab/setpoint|23 °C", hidden: false, nearest: false }, // its own nearest point (idxs)
      { text: "lab/humidity|41 %", hidden: false, nearest: false },
    ]);
    // Right of and below the pointer
    assert.equal(box.style.left, "112px");
    assert.equal(box.style.top, "127px");
  });

  it("shows an en dash for a line without a value and highlights only the shown lines", () => {
    const { u, move, rows } = setup();
    u.series[3].show = false; // hidden in the legend
    // Temperature has a gap (null) at 102, the setpoint no point at all
    move({ idx: 2, idxs: [2, 2, null, 2], left: 10, top: 199 });
    assert.deepEqual(rows(), [
      { text: "lab/temperature|–", hidden: false, nearest: false },
      { text: "lab/setpoint|–", hidden: false, nearest: false },
      { text: "lab/humidity|42 %", hidden: true, nearest: false },
    ]);
    u.series[3].show = true;
    move({ idx: 2, idxs: [2, 2, null, 2], left: 10, top: 199 });
    assert.equal(rows()[2].nearest, true);
    assert.equal(rows()[2].hidden, false);
  });

  it("flips near the right and bottom edges of the chart", () => {
    const { box, move } = setup();
    move({ idx: 0, idxs: [0, 0, 0, 0], left: 380, top: 190 });
    // Left of the pointer (380 - 12 - 180), above it (190 - 12 - 90): 290 px of the chart are below the plot top
    assert.equal(box.style.left, "188px");
    assert.equal(box.style.top, "88px");
    // Below the pointer, over the time axis: the chart reaches 290 px below the top of the plot area
    move({ idx: 0, idxs: [0, 0, 0, 0], left: 380, top: 150 });
    assert.equal(box.style.top, "162px");
  });

  it("hides the tooltip when the cursor leaves the plot or is on no point", () => {
    const { box, move } = setup();
    move({ idx: 0, idxs: [0, 0, 0, 0], left: 100, top: 100 });
    assert.equal(box.hidden, false);
    move({ idx: null, idxs: [null, null, null, null], left: -10, top: -10 });
    assert.equal(box.hidden, true);
    move({ idx: 0, idxs: [0, 0, 0, 0], left: 100, top: 100 });
    move({ idx: 0, left: -10 });
    assert.equal(box.hidden, true);
  });

  it("moves the cursor to a touch on the plot", () => {
    const { u } = setup();
    for (const [type, x, y] of [
      ["touchstart", 150, 60],
      ["touchmove", 210, 70],
    ]) {
      const event = new Event(type);
      event.touches = [{ clientX: x, clientY: y }];
      u.over.dispatchEvent(event);
    }
    assert.deepEqual(u.cursorCalls, [
      { left: 100, top: 50 },
      { left: 160, top: 60 },
    ]);
  });
});
