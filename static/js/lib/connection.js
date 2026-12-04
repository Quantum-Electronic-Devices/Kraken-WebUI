/**
 * Connection and session state shared by all pages.
 *
 * Pages report what their requests saw with `reportConnection(state)`; the site header (pages/header.js) listens,
 * re-checks the server and shows the notice: "ok" (hidden), "lost" (server unreachable, e.g. while it restarts) or
 * "expired" (the server answers 401, the user must log in again).
 */

import { ApiError } from "./api.js";

export const CONNECTION_EVENT = "kraken:connection";

const UNREACHABLE = new Set([502, 503, 504]);

/** Classify a failed request: "expired" (401), "lost" (network error or proxy error page) or "ok" (an API error). */
export function connectionState(error) {
  if (!(error instanceof ApiError)) {
    return "lost";
  }
  if (error.status === 401) {
    return "expired";
  }
  return UNREACHABLE.has(error.status) && !error.fromApi ? "lost" : "ok";
}

/** Tell the connection watcher in the header what a request saw. */
export function reportConnection(state, doc = globalThis.document) {
  doc.dispatchEvent(new CustomEvent(CONNECTION_EVENT, { detail: { state } }));
}
