/**
 * The "Live" line under the title of the configuration lists and the service settings (components/live_line.html,
 * web/live_line.py): whether the page follows the changes, and when and by whom the last change was made, e.g.
 * "Live · last change 2026-12-07 14:02 by alice". The server renders it with the current state, so it does not appear
 * after the page has loaded; the pages keep it up to date with `showLive()`. The time is absolute, so the text only
 * changes with the state.
 *
 * `last` is {at, user, outside} or null: the time in ISO 8601, the user (null if unknown) and whether an unknown user
 * means that the change was made outside the web interface (e.g. with mongosh).
 */

import { formatDateTime } from "./format.js";

export const UNAVAILABLE = "Live updates unavailable";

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
