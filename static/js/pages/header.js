/**
 * The site header (every page): shows the MQTT listener state and watches the connection to the server.
 *
 * While the server is unreachable (e.g. it restarts) a "connection lost" notice is shown and the status is re-checked
 * every RETRY_INTERVAL ms. If the server answers again with 401, the session is gone (e.g. a new secret key): the
 * notice then asks the user to log in again. Pages report their own failures with lib/connection.js. The status is
 * also checked at once when the browser goes on- or offline and when the tab is shown or focused again.
 */

import { getJSON, loginUrl } from "../lib/api.js";
import { CONNECTION_EVENT, connectionState } from "../lib/connection.js";
import { h, icon } from "../lib/dom.js";

export const POLL_INTERVAL = 5000;
export const RETRY_INTERVAL = 3000;
export const LOST_TEXT = "Connection to the server lost. Reconnecting…";
export const EXPIRED_TEXT = "Your session has expired. Please log in again to continue.";

/** Fetch the status once and update the dot. Returns {state, connection}. */
export async function updateStatus(el, { fetchFn = globalThis.fetch } = {}) {
  let state;
  let connection = "ok";
  try {
    const status = await getJSON(el.dataset.statusUrl, { fetchFn });
    state = status.connected ? "connected" : status.state;
  } catch (error) {
    connection = connectionState(error);
    state = connection === "expired" ? "unknown" : "unreachable";
  }
  el.classList.toggle("status-dot--ok", state === "connected");
  el.classList.toggle("status-dot--error", state !== "connected");
  el.textContent = state === "connected" ? "MQTT connected" : `MQTT ${state}`;
  return { state, connection };
}

/** Show the notice for a connection state ("ok" hides it). */
export function renderNotice(notice, connection, loc) {
  if (notice.dataset.connection === connection) {
    return; // do not rebuild: screen readers would announce it again
  }
  notice.dataset.connection = connection;
  notice.hidden = connection === "ok";
  notice.classList.toggle("alert--warning", connection === "lost");
  notice.classList.toggle("alert--error", connection === "expired");
  if (connection === "lost") {
    notice.replaceChildren(icon("warning"), h("span", {}, LOST_TEXT));
  } else if (connection === "expired") {
    notice.replaceChildren(icon("cross"), h("span", {}, `${EXPIRED_TEXT} `, h("a", { class: "connection-notice__login", href: loginUrl(loc) }, "Log in")));
  } else {
    notice.replaceChildren();
  }
}

/**
 * Show the status, poll it and watch the connection. Returns the watcher {notice, check(), ready}.
 * Polling stops once the session expired: the next request would go to the login page anyway.
 */
export function mount(
  el,
  {
    fetchFn = globalThis.fetch,
    setTimeoutFn = globalThis.setTimeout,
    clearTimeoutFn = globalThis.clearTimeout,
    doc = globalThis.document,
    win = globalThis.window,
    loc = globalThis.location,
  } = {},
) {
  const notice = h("div", { class: "alert connection-notice", role: "alert", hidden: true });
  // The dock has no height: the notice floats over the page, right below the header, and sticks to the top of the
  // window when scrolling (see .connection-notice-dock in kraken.css).
  const dock = h("div", { class: "connection-notice-dock" }, notice);
  (el.closest(".site-header") ?? el).after(dock);
  const watcher = { notice, connection: "ok", timer: null, leaving: false };

  const show = (connection) => {
    // Requests are aborted when the page is left: that is no lost connection.
    if (watcher.leaving && connection === "lost") {
      return;
    }
    watcher.connection = connection;
    renderNotice(notice, connection, loc);
  };
  const schedule = (delay) => {
    clearTimeoutFn(watcher.timer);
    watcher.timer = watcher.connection === "expired" ? null : setTimeoutFn(watcher.check, delay);
  };
  watcher.check = async () => {
    const { connection } = await updateStatus(el, { fetchFn });
    show(connection);
    schedule(watcher.connection === "lost" ? RETRY_INTERVAL : POLL_INTERVAL);
  };

  doc.addEventListener(CONNECTION_EVENT, (event) => {
    const { state } = event.detail;
    if (state === "lost") {
      if (watcher.connection !== "expired") {
        schedule(0); // check now; the notice is shown if the status cannot be fetched either
      }
    } else if (state !== watcher.connection) {
      show(state);
      schedule(POLL_INTERVAL);
    }
  });
  win.addEventListener("beforeunload", () => (watcher.leaving = true));
  const checkNow = () => watcher.check();
  for (const type of ["online", "offline", "focus"]) {
    win.addEventListener(type, checkNow);
  }
  doc.addEventListener("visibilitychange", () => doc.visibilityState === "visible" && checkNow());
  watcher.ready = watcher.check();
  return watcher;
}

export function autoMount(doc = globalThis.document) {
  const el = doc?.querySelector("[data-status='mqtt']");
  return el ? mount(el) : null;
}

autoMount();
