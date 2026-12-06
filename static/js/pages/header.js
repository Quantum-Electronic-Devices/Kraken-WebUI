/**
 * The site header (every page): shows the MQTT listener state and watches the connection to the server.
 *
 * Both come from the WebSocket of the page (lib/socket.js): the server pushes the listener state ("status" stream)
 * whenever it changes. While the socket is closed (e.g. the server restarts) a "connection lost" notice is shown and
 * the socket reconnects. If the server closes it as unauthorized (4401, the 401 of the JSON API), the session is gone
 * (e.g. a new secret key or a logout in another tab): the notice then asks the user to log in again. Pages report the
 * failures of their own requests with lib/connection.js. The socket reconnects at once when the browser goes online and
 * when the tab is shown or focused again.
 */

import { loginUrl } from "../lib/api.js";
import { CONNECTION_EVENT } from "../lib/connection.js";
import { h, icon } from "../lib/dom.js";
import { sharedSocket } from "../lib/socket.js";

export const LOST_TEXT = "Connection to the server lost. Reconnecting…";
export const EXPIRED_TEXT = "Your session has expired. Please log in again to continue.";

/** Show a listener state ("connected", "disconnected", ..., or "unreachable"/"unknown" without a connection). */
export function renderStatus(el, state) {
  el.classList.toggle("status-dot--ok", state === "connected");
  el.classList.toggle("status-dot--error", state !== "connected");
  el.textContent = state === "connected" ? "MQTT connected" : `MQTT ${state}`;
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

/** Show the status and watch the connection of `socket` (a LiveSocket). Returns the watcher {notice, connection}. */
export function mount(el, { socket, doc = globalThis.document, win = globalThis.window, loc = globalThis.location } = {}) {
  const notice = h("div", { class: "alert connection-notice", role: "alert", hidden: true });
  // The dock has no height: the notice floats over the page, right below the header, and sticks to the top of the
  // window when scrolling (see .connection-notice-dock in kraken.css).
  const dock = h("div", { class: "connection-notice-dock" }, notice);
  (el.closest(".site-header") ?? el).after(dock);
  const watcher = { notice, connection: "ok", leaving: false };

  const show = (connection) => {
    watcher.connection = connection;
    renderNotice(notice, connection, loc);
  };

  socket.onState((state) => {
    // The socket is closed when the page is left: that is no lost connection. Some browsers (Firefox) report it while
    // the page is still shown, so neither the status nor the notice may change.
    if (watcher.leaving && state === "lost") {
      return;
    }
    if (state === "open") {
      show("ok");
    } else {
      renderStatus(el, state === "expired" ? "unknown" : "unreachable");
      show(state);
    }
  });
  socket.subscribe("status", (status) => renderStatus(el, status.connected ? "connected" : status.state));

  doc.addEventListener(CONNECTION_EVENT, (event) => {
    const { state } = event.detail;
    if (state === "lost") {
      if (watcher.connection !== "expired") {
        socket.reconnect(); // the socket tells whether the server is reachable
      }
    } else if (state !== watcher.connection) {
      show(state);
      if (state === "ok") {
        socket.reconnect(); // e.g. logged in again in another tab
      }
    }
  });
  win.addEventListener("beforeunload", () => (watcher.leaving = true));
  const reconnect = () => socket.reconnect();
  for (const type of ["online", "focus"]) {
    win.addEventListener(type, reconnect);
  }
  doc.addEventListener("visibilitychange", () => doc.visibilityState === "visible" && reconnect());
  return watcher;
}

export function autoMount(doc = globalThis.document) {
  const el = doc?.querySelector("[data-status='mqtt']");
  const socket = el ? sharedSocket(doc) : null;
  return socket ? mount(el, { socket }) : null;
}

autoMount();
