// Provide a browser-like global environment (window, document, ...) for the unit tests.
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/" });
// Node ships its own Event classes; the jsdom ones must win, or dispatchEvent() rejects them.
const replace = [
  "window",
  "document",
  "location",
  "HTMLElement",
  "SVGElement",
  "Node",
  "Event",
  "CustomEvent",
  "KeyboardEvent",
  "MouseEvent",
  "DOMParser",
];
for (const key of replace) {
  Object.defineProperty(globalThis, key, { value: dom.window[key], configurable: true, writable: true });
}
