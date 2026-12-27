/**
 * The "Live" line under the title of the configuration lists, the topology, the service settings, the users and the
 * profile (components/live_line.html, web/live_line.py): whether the page follows the changes, and when and by whom the
 * last change was made, e.g. "Live · last change 2026-12-07 14:02 by alice". The server renders it with the current
 * state, so it does not appear after the page has loaded; the pages keep it up to date with `showLive()`. The time is
 * absolute, so the text only changes with the state. It is shown in the time zone of the browser. The server does not
 * know that zone, so it renders the last change as data only and the pages add it to the text with `showRendered()`.
 *
 * `last` is {at, user, outside} or null: the time in ISO 8601, the user (null if unknown) and whether an unknown user
 * means that the change was made outside the web interface (e.g. with mongosh).
 *
 * The pages that follow a stream of the WebSocket (the service settings, the users and the profile) show its connection
 * on the line, see `followConnection()`.
 */

import { h } from "./dom.js";
import { formatDateTime } from "./format.js";

export const UNAVAILABLE = "Live updates unavailable";
/** The reason shown while the WebSocket of the page is disconnected. */
export const LOST_REASON = "The connection to the server was lost, reconnecting …";

/** The line the server rendered, or a new one ("Live", green) that the page still has to place. */
export function findLiveLine(doc) {
  return (
    doc.getElementById("live-line") ??
    h("p", { id: "live-line", class: "live-line status-dot status-dot--ok", role: "status" }, "Live")
  );
}

/** The status the server rendered the line with: {live, reason}. */
export function readStatus(el) {
  return { live: !el.classList.contains("status-dot--error"), reason: el.title };
}

/** The last change of a response or message with `{updated_at, updated_by}`, or null. */
export function lastChange(body) {
  return body.updated_at ? { at: body.updated_at, user: body.updated_by ?? null, outside: false } : null;
}

/** The text of the line. `status` is {live, reason}. */
export function liveText(status, last) {
  if (!status.live) {
    return UNAVAILABLE;
  }
  if (!last) {
    return "Live";
  }
  const who = last.user ? ` by ${last.user}` : last.outside ? " outside the web UI" : "";
  return `Live · last change ${formatDateTime(last.at)}${who}`;
}

/** The last change the server rendered the line with (its data attributes), or null. */
export function readLast(el) {
  const { lastAt, lastUser } = el?.dataset ?? {};
  if (!lastAt) {
    return null;
  }
  return { at: lastAt, user: lastUser ?? null, outside: lastUser === undefined && "lastOutside" in el.dataset };
}

/** The newer of two last changes (either may be null). */
export function newerChange(a, b) {
  if (!a || !b) {
    return a ?? b;
  }
  return new Date(b.at) > new Date(a.at) ? b : a;
}

/** Show the state on the line `el`: the text, the green or red dot and the tooltip (`hint` while live). */
export function showLive(el, status, last, hint) {
  el.textContent = liveText(status, last);
  el.classList.toggle("status-dot--ok", Boolean(status.live));
  el.classList.toggle("status-dot--error", !status.live);
  el.title = status.live ? hint : (status.reason ?? "");
}

/**
 * Report the connection of the WebSocket `socket` of the page (lib/socket.js) as the status of the line:
 * `onStatus({live, reason})` is called on every change of the connection.
 */
export function followConnection(socket, win, onStatus) {
  let leaving = false;
  win?.addEventListener("beforeunload", () => (leaving = true));
  socket.onState((connection) => {
    // The socket is closed when the page is left: that is no lost connection (see pages/header.js)
    if (leaving && connection === "lost") {
      return;
    }
    onStatus(connection === "open" ? { live: true } : { live: false, reason: LOST_REASON });
  });
}

/** Add the last change to the line `el` the server rendered (or null), which shows only its data attributes. */
export function showRendered(el) {
  if (el) {
    showLive(el, readStatus(el), readLast(el), el.title);
  }
}
