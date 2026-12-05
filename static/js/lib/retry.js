/**
 * Loading a page while the configuration database or the server is unavailable: the page shows why and tries again
 * every RETRY_INTERVAL ms, until the data is loaded or the error is one that a retry cannot fix.
 */

import { connectionState } from "./connection.js";
import { h, icon } from "./dom.js";

export const RETRY_INTERVAL = 5000;

/** True if a failed request is retried: the configuration database is unavailable or the server is unreachable. */
export function isRetryable(error) {
  const connection = connectionState(error);
  return connection === "lost" || (connection === "ok" && error.status === 503);
}

/**
 * The message for a failed load of `subject` (e.g. "topology"), or null if a retry cannot fix the error, e.g.
 * "The configuration database is unavailable. The topology is shown again as soon as the database is reachable."
 */
export function unavailableMessage(error, subject) {
  if (connectionState(error) === "lost") {
    return `The connection to the server is lost. The ${subject} is shown again as soon as the server is reachable.`;
  }
  if (isRetryable(error)) {
    return `${error.message} The ${subject} is shown again as soon as the database is reachable.`;
  }
  return null;
}

/** The error alert of a page that could not be loaded. */
export function errorAlert(message) {
  return h("div", { class: "alert alert--error", role: "alert" }, icon("cross"), h("span", {}, message));
}

/**
 * Call `load()` until it succeeds. After each failure, `onError(error)` is called; the next attempt follows after
 * RETRY_INTERVAL ms (with `setTimeoutFn`) if the error is retryable (see isRetryable) and `alive()` still holds (the page
 * is shown).
 * Resolves to the result of `load()`, or `undefined` if loading was given up.
 */
export async function loadWithRetry(load, { onError, alive, setTimeoutFn }) {
  for (;;) {
    try {
      return await load();
    } catch (error) {
      onError(error);
      if (!isRetryable(error)) {
        return undefined;
      }
      await new Promise((resolve) => setTimeoutFn(resolve, RETRY_INTERVAL));
      if (!alive()) {
        return undefined;
      }
    }
  }
}
