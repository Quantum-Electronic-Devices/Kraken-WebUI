/** Shows the MQTT listener state in the site header (every page). */

import { getJSON } from "../lib/api.js";

export const POLL_INTERVAL = 15000;

/** Fetch the status once and update the dot. Returns the state. */
export async function updateStatus(el, { fetchFn = globalThis.fetch } = {}) {
  let state = "unknown";
  try {
    const status = await getJSON(el.dataset.statusUrl, { fetchFn });
    state = status.connected ? "connected" : status.state;
  } catch {
    state = "unreachable";
  }
  el.classList.toggle("status-dot--ok", state === "connected");
  el.classList.toggle("status-dot--error", state !== "connected");
  el.textContent = state === "connected" ? "MQTT connected" : `MQTT ${state}`;
  return state;
}

/** Start polling. Returns the interval id. */
export function mount(el, { fetchFn = globalThis.fetch, setIntervalFn = globalThis.setInterval } = {}) {
  updateStatus(el, { fetchFn });
  return setIntervalFn(() => updateStatus(el, { fetchFn }), POLL_INTERVAL);
}

export function autoMount(doc = globalThis.document) {
  const el = doc?.querySelector("[data-status='mqtt']");
  return el ? mount(el) : null;
}

autoMount();
