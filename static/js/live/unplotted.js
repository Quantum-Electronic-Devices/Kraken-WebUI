/**
 * The warning sign of a live chart: it names the selected channels of the chart with values that are not plotted in the
 * time window, and why. The window ends at the server clock, so the values of a sensor with a wrong clock lie outside.
 */

import { h, icon } from "../lib/dom.js";

/**
 * The seconds a timestamp may be ahead of the server clock without a warning: such a point is plotted after the next
 * redraw of the page (pages/live.js, TICK_INTERVAL).
 */
export const AHEAD_TOLERANCE = 1;

/** A duration in seconds as "42 s", "3 min", "2 h" or "5 d", rounded down. */
export function formatDuration(seconds) {
  const units = [
    [86400, "d"],
    [3600, "h"],
    [60, "min"],
  ];
  const [size, name] = units.find(([unit]) => seconds >= unit) ?? [1, "s"];
  return `${Math.floor(seconds / size)} ${name}`;
}

/**
 * Why the newest value of a channel is not plotted, or null if that needs no warning. `newest` is its timestamp (null:
 * no value), `start` the start of the window (-Infinity for a channel with points in the window) and `clock` the server
 * clock, all in Unix seconds.
 */
export function unplottedReason(newest, start, clock) {
  if (newest === null) {
    return "no values received";
  }
  if (newest - clock >= AHEAD_TOLERANCE) {
    return `timestamps ${formatDuration(newest - clock)} ahead of the server clock`;
  }
  if (newest < start) {
    return `newest value ${formatDuration(start - newest)} older than the window`;
  }
  return null; // paused before the value came, or it is plotted with the next redraw
}

/**
 * The warning sign in the corner of a chart, hidden at first. It can be focused; its text is shown on hover and focus.
 * Returns {el, show(messages)}: `messages` are the sentences of the channels with values that are not plotted, none
 * hides the sign.
 */
export function plotWarning() {
  const text = h("div", { class: "live-tooltip live-chart__warning-text", aria: { hidden: "true" } });
  const el = h(
    "div",
    { class: "live-chart__warning", role: "img", tabindex: "0", hidden: true },
    icon("warning"),
    text,
  );
  const show = (messages) => {
    el.hidden = !messages.length;
    el.setAttribute("aria-label", `Values not plotted: ${messages.join("; ")}`);
    text.replaceChildren(
      h("div", { class: "live-chart__warning-title" }, "Values not plotted"),
      ...messages.map((message) => h("div", {}, message)),
    );
  };
  return { el, show };
}
