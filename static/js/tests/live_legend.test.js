import assert from "node:assert/strict";
import { after, afterEach, before, describe, it } from "node:test";

// The vendored uPlot draws on a canvas, which jsdom does not have: drawing calls do nothing.
const noop = () => {};
const context = new Proxy(
  {},
  {
    get: (target, key) => (key in target ? target[key] : key === "measureText" ? () => ({ width: 0 }) : noop),
    set: (target, key, value) => {
      target[key] = value;
      return true;
    },
  },
);
const GLOBALS = {
  devicePixelRatio: 1,
  matchMedia: () => ({ addEventListener: noop, removeEventListener: noop }),
  Path2D: class {
    constructor() {
      return new Proxy(this, { get: () => noop });
    }
  },
};

describe("legend clicks with the vendored uPlot", () => {
  const saved = {};
  let uPlot;
  let getContext;
  let chart;

  before(async () => {
    for (const [key, value] of Object.entries(GLOBALS)) {
      saved[key] = globalThis[key];
      globalThis[key] = value;
    }
    getContext = window.HTMLCanvasElement.prototype.getContext;
    window.HTMLCanvasElement.prototype.getContext = () => context;
    uPlot = (await import("../../vendor/uplot/uPlot.esm.js")).default;
  });

  after(() => {
    window.HTMLCanvasElement.prototype.getContext = getContext;
    Object.assign(globalThis, saved);
  });

  afterEach(async () => {
    await new Promise((resolve) => setTimeout(resolve)); // uPlot draws in a microtask
    chart.destroy();
    chart.root.remove();
  });

  /** A chart with the lines a, b, c (series 1 to 3; series 0 is the time). */
  function createChart() {
    const el = document.createElement("div");
    document.body.append(el);
    const options = {
      width: 400,
      height: 200,
      series: [{ label: "Time" }, { label: "a" }, { label: "b" }, { label: "c" }],
      // The legend of the live page, see chartOptions() of live/charts.js
      legend: { show: true, live: false, isolate: true },
    };
    chart = new uPlot(
      options,
      [
        [1, 2],
        [1, 2],
        [3, 4],
        [5, 6],
      ],
      el,
    );
  }

  const labels = () => [...chart.root.querySelectorAll(".u-legend .u-label")];

  /** Click the label of series `index` (1 to 3), with the modifier keys in `keys`. */
  function click(index, keys = {}) {
    const label = labels().find((el) => el.textContent === chart.series[index].label);
    label.dispatchEvent(new MouseEvent("click", { bubbles: true, ...keys }));
  }

  const shown = () => chart.series.slice(1).map((series) => series.show);

  it("shows only the clicked line when all lines are shown", () => {
    createChart();
    assert.deepEqual(shown(), [true, true, true]);
    click(2);
    assert.deepEqual(shown(), [false, true, false]);
    // The legend marks the hidden lines
    assert.deepEqual(
      labels().map((label) => [label.textContent, label.closest(".u-series").classList.contains("u-off")]),
      [
        ["a", true],
        ["b", false],
        ["c", true],
      ],
    );
  });

  it("shows all lines again on a click on the only shown line", () => {
    createChart();
    click(2);
    click(2);
    assert.deepEqual(shown(), [true, true, true]);
  });

  it("shows only the clicked line when some lines are hidden", () => {
    createChart();
    click(3, { ctrlKey: true });
    assert.deepEqual(shown(), [true, true, false]);
    click(1); // a shown line
    assert.deepEqual(shown(), [true, false, false]);
    click(3); // a hidden line
    assert.deepEqual(shown(), [false, false, true]);
  });

  it("hides or shows just the clicked line on Ctrl+click or Cmd+click, also the last shown one", () => {
    createChart();
    click(1, { ctrlKey: true });
    assert.deepEqual(shown(), [false, true, true]);
    click(1, { metaKey: true });
    assert.deepEqual(shown(), [true, true, true]);
    click(2);
    click(2, { ctrlKey: true });
    assert.deepEqual(shown(), [false, false, false]);
    click(3, { metaKey: true });
    assert.deepEqual(shown(), [false, false, true]);
    // No line shown: a plain click shows all again
    click(3, { ctrlKey: true });
    click(1);
    assert.deepEqual(shown(), [true, true, true]);
  });
});
