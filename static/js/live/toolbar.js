/** The head of the live page: the state of the stream, the message rate and the buttons for the plots. */

import { h, s } from "../lib/dom.js";
import { formatRate } from "../lib/format.js";
import { WINDOWS } from "./options.js";

const STATUS = {
  idle: ["No channels selected", null],
  connecting: ["Connecting…", null],
  connected: ["Streaming from MQTT", "status-dot--ok"],
  reconnecting: ["Reconnecting…", "status-dot--error"],
  closed: ["Stream closed", "status-dot--error"],
};

function pauseIcon(paused) {
  const shapes = paused
    ? [s("path", { d: "M6 4l14 8-14 8z" })]
    : [
        s("rect", { x: "5", y: "4", width: "5", height: "16" }),
        s("rect", { x: "14", y: "4", width: "5", height: "16" }),
      ];
  return s(
    "svg",
    { viewBox: "0 0 24 24", fill: "currentColor", class: "live-pause__icon", aria: { hidden: "true" } },
    shapes,
  );
}

export class Toolbar {
  /** `windowSeconds` is the time window at the start; the callbacks are called when a button is clicked. */
  constructor(windowSeconds, { onWindow, onPause, onExport }) {
    this.statusEl = h("span", { class: "status-dot", role: "status" });
    this.rateEl = h("span");
    this.pausedEl = h("span", { hidden: true }, " · plots paused");
    this.windowButtons = WINDOWS.map((option) =>
      h(
        "button",
        {
          type: "button",
          class: "button button--small",
          aria: { pressed: String(option.seconds === windowSeconds) },
          on: { click: () => onWindow(option.seconds) },
        },
        option.label,
      ),
    );
    this.pauseLabel = h("span", {}, "Pause");
    this.pauseButton = h(
      "button",
      {
        type: "button",
        class: "button button--small live-pause",
        aria: { pressed: "false", label: "Pause plots" },
        on: { click: onPause },
      },
      pauseIcon(false),
      this.pauseLabel,
    );
    this.exportButton = h(
      "button",
      { type: "button", class: "button button--small", disabled: true, on: { click: onExport } },
      "Export CSV",
    );
    this.el = h(
      "div",
      { class: "page-head live-head" },
      h(
        "div",
        {},
        h("h1", {}, "Live data"),
        h(
          "p",
          { class: "page-head__lead" },
          this.statusEl,
          " · ",
          this.rateEl,
          " · plots grouped by unit",
          this.pausedEl,
        ),
      ),
      h(
        "div",
        { class: "live-toolbar" },
        h("div", { class: "button-group", role: "group", aria: { label: "Time window" } }, this.windowButtons),
        this.pauseButton,
        this.exportButton,
      ),
    );
  }

  /** Show the state of the stream, a key of STATUS. */
  setStatus(state) {
    const [text, modifier] = STATUS[state];
    this.status = state;
    this.statusEl.textContent = text;
    this.statusEl.classList.toggle("status-dot--ok", modifier === "status-dot--ok");
    this.statusEl.classList.toggle("status-dot--error", modifier === "status-dot--error");
  }

  setRate(rate) {
    this.rateEl.textContent = formatRate(rate);
  }

  setWindow(seconds) {
    WINDOWS.forEach((option, i) =>
      this.windowButtons[i].setAttribute("aria-pressed", String(option.seconds === seconds)),
    );
  }

  setPaused(paused) {
    this.pauseButton.setAttribute("aria-pressed", String(paused));
    this.pauseButton.firstChild.replaceWith(pauseIcon(paused));
    this.pauseLabel.textContent = paused ? "Resume" : "Pause";
    this.pausedEl.hidden = !paused;
  }
}
