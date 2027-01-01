/**
 * Live updates of the configuration database: the client of the event stream "config-changes" of the WebSocket of the
 * page (lib/socket.js, see realtime/consumers.py) and small helpers shared by the configuration and topology pages.
 *
 * Events of the stream:
 *  - `status` {live, reason?}: whether changes are streamed (sent first on every subscription and on every change),
 *  - `change` {op: "insert" | "update" | "delete", slug, id, document, revision, user, time},
 *  - `rows` {id}: the database sections of a sensor changed (id null: those of any sensor may have changed),
 *  - `reset` {}: events may have been missed, the page must reload its data.
 *
 * Events are lost until the server follows the changes for the page: between loading the data and the first connection,
 * and while the socket is disconnected (it reconnects on its own). The first `status` of each connection tells that the
 * server does, so it is reported like a `reset`, too.
 */

/** The tooltip of the "Live" line of the configuration and topology pages while it is green. */
export const LIVE_HINT = "Changes are written to MongoDB. The running Kraken nodes pick them up immediately.";
/** The reason shown while the socket is disconnected. */
export const LOST_REASON = "the connection to the server was lost, reconnecting …";
/** The reason shown once the socket gave up (the session expired). */
export const CLOSED_REASON = "the connection to the server was closed, reload the page";

/** The event stream of the changes, see realtime/consumers.py. */
export const CONFIG_CHANGES = "config-changes";

/**
 * Follow the changes of the configuration database over `socket` (a LiveSocket). Returns {close()} or null without a
 * socket.
 *
 * `onStatus({live, reason})` is called for `status` events and when the connection is lost; `onChange(change)` for
 * every `change` event; `onRows(id)` for every `rows` event; `onReset()` for `reset` events and once
 * the server follows the changes, at first and after each reconnect.
 */
export function openConfigStream(
  socket,
  { onStatus = () => {}, onChange = () => {}, onRows = () => {}, onReset = () => {} } = {},
) {
  if (!socket) {
    return null;
  }
  let missed = true; // whether changes may have been missed since the page was loaded
  const removeState = socket.onState((state) => {
    if (state === "lost" || state === "expired") {
      missed = true;
      onStatus({ live: false, reason: state === "expired" ? CLOSED_REASON : LOST_REASON });
    }
  });
  const unsubscribe = socket.listen(CONFIG_CHANGES, (event, data) => {
    if (event === "status" && data) {
      onStatus(data);
      if (missed) {
        missed = false;
        onReset();
      }
    } else if (event === "change" && data?.op && data.slug) {
      onChange(data);
    } else if (event === "rows" && data) {
      onRows(data.id);
    } else if (event === "reset") {
      onReset();
    }
  });
  return {
    close: () => {
      removeState();
      unsubscribe();
    },
  };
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

/** Calls `fn` `delay` ms after the last call of the returned function (timers injectable for tests). */
export function debounce(
  fn,
  delay,
  { setTimeoutFn = globalThis.setTimeout, clearTimeoutFn = globalThis.clearTimeout } = {},
) {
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
