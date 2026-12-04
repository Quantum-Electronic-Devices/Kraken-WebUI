/**
 * Live updates of the configuration database: the client of the change stream `GET /api/config/stream/`
 * (Server-Sent Events, URL name configdb:stream) and small helpers shared by the configuration and topology pages.
 *
 * Events of the stream:
 *  - `status` {live, reason?}: whether changes are streamed (sent first on every connection and on every change),
 *  - `change` {op: "insert" | "update" | "delete", slug, id, document, revision, user, time},
 *  - `reset` {}: events may have been missed, the page must reload its data.
 *
 * EventSource reconnects on its own (the server sends `retry: 5000`). While it is disconnected, events are lost, so a
 * reconnect is reported like a `reset`.
 */

/** The reason shown while the stream is disconnected. */
export const LOST_REASON = "the connection to the server was lost, reconnecting …";
/** The reason shown once the browser gave up (e.g. the session expired). */
export const CLOSED_REASON = "the connection to the server was closed, reload the page";

const EVENTSOURCE_CLOSED = 2;

function parse(event) {
  try {
    return JSON.parse(event.data);
  } catch {
    return null;
  }
}

/**
 * Subscribe to the change stream at `url`. Returns {source, close()} or null if there is no URL or no EventSource.
 *
 * `onStatus({live, reason})` is called for `status` events and when the connection is lost; `onChange(change)` for
 * every `change` event; `onReset()` for `reset` events and after a reconnect.
 */
export function openConfigStream(url, { EventSourceClass = globalThis.EventSource, onStatus = () => {}, onChange = () => {}, onReset = () => {} } = {}) {
  if (!url || !EventSourceClass) {
    return null;
  }
  const source = new EventSourceClass(url);
  let lost = false;
  source.addEventListener("open", () => {
    if (lost) {
      lost = false;
      onReset();
    }
  });
  source.addEventListener("error", () => {
    lost = true;
    onStatus({ live: false, reason: source.readyState === EVENTSOURCE_CLOSED ? CLOSED_REASON : LOST_REASON });
  });
  source.addEventListener("status", (event) => {
    const status = parse(event);
    if (status) {
      onStatus(status);
    }
  });
  source.addEventListener("change", (event) => {
    const change = parse(event);
    if (change && change.op && change.slug) {
      onChange(change);
    }
  });
  source.addEventListener("reset", () => onReset());
  return { source, close: () => source.close() };
}

/**
 * Apply a change event to the documents of its collection. Returns the new list (the input is not modified):
 * insert and update replace the document with the same id or append it, delete removes it.
 */
export function applyChange(documents, change) {
  const rest = documents.filter((doc) => doc.id !== change.id);
  if (change.op === "delete" || !change.document) {
    return rest;
  }
  const index = documents.findIndex((doc) => doc.id === change.id);
  if (index < 0) {
    return [...rest, change.document];
  }
  const next = [...documents];
  next[index] = change.document;
  return next;
}

/** "14:32:07" (local time) of an ISO 8601 time, or of `fallback` (a Date) if the time is missing or invalid. */
export function clockTime(value, fallback = new Date()) {
  const parsed = value ? new Date(value) : null;
  const date = parsed && !Number.isNaN(parsed.getTime()) ? parsed : fallback;
  const pad = (number) => String(number).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** "just now", "1 minute ago", "5 minutes ago", "2 hours ago" for an age in milliseconds. */
export function relativeTime(ms) {
  const minutes = Math.floor(ms / 60000);
  if (minutes < 1) {
    return "just now";
  }
  if (minutes < 60) {
    return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours} hour${hours === 1 ? "" : "s"} ago`;
}

/** Calls `fn` `delay` ms after the last call of the returned function (timers injectable for tests). */
export function debounce(fn, delay, { setTimeoutFn = globalThis.setTimeout, clearTimeoutFn = globalThis.clearTimeout } = {}) {
  let timer = null;
  return () => {
    if (timer !== null) {
      clearTimeoutFn(timer);
    }
    timer = setTimeoutFn(() => {
      timer = null;
      fn();
    }, delay);
  };
}
