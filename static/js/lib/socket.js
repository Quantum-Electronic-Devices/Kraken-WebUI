/**
 * The WebSocket of the page (`ws/live/`, see realtime/consumers.py): the server pushes the live state, so the pages do
 * not poll the JSON API. One connection per page is shared by the header and the page (`sharedSocket()`).
 *
 * `subscribe(stream, onUpdate)` calls `onUpdate(data)` with the current state of the stream at once (once the socket is
 * open) and again whenever it changes. The data is the document of the JSON API: "status" (/api/live/status/),
 * "devices" (/api/live/devices/), "channels" (/api/live/channels/) and "logs:<node_id>" (/api/live/nodes/<id>/logs/).
 *
 * `listen(stream, onEvent, params)` follows an event stream: "config-changes" (the changes of the configuration
 * database) or "data" (the live data points, `params` {topics: [MQTT topic filters]}). `onEvent(event, data)` is called
 * for every event as it comes, e.g. ("change", {...}) or ("data", [points]); nothing is replayed. Listening again
 * replaces the handler and the params, e.g. other topics. Events sent while the connection was lost are missed, so a
 * page reloads its data when the socket is open again after a loss.
 *
 * `onState(listener)` reports the connection: "open", "lost" (closed, reconnecting with backoff) or "expired" (the
 * server closed it with UNAUTHORIZED: the session is gone, no reconnect); it returns a function that removes the
 * listener. After a reconnect the streams are subscribed again, so the server sends their current state again.
 * `reconnect()` connects at once, e.g. when the browser is online again; it also tries an expired connection again, as
 * the user may have logged in again in another tab.
 * `renew()` replaces the connection at once, e.g. when the session key changed.
 *
 * The first message of the server names the user of the connection ("hello"). The session cookie is shared by the tabs
 * of the browser: after a logout and a login as another user in one tab, the others reconnect as the new user. A page
 * rendered for another user than the one of the connection (`user`, the data-user attribute) is out of date, so the
 * socket is closed before any data of the new user is shown, and `onUserChange()` reloads the page.
 *
 * The "hello" and the "data" events carry the time of the server (`time`, Unix seconds). `clockOffset` is the server
 * clock minus the clock of the browser in seconds at the last of them, 0 before the first.
 */

/** The close code of the server for a connection without a valid session (the 401 of the JSON API). */
export const UNAUTHORIZED = 4401;
/** The delay before the first reconnect (ms); it doubles with every failed attempt up to RECONNECT_MAX. */
export const RECONNECT_MIN = 1000;
export const RECONNECT_MAX = 5000;

const OPEN = 1;

/** The ws: or wss: URL of a path, on the server of the page. */
export function socketUrl(path, loc = globalThis.location) {
  const url = new URL(path, loc.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.href;
}

export class LiveSocket {
  constructor(
    url,
    {
      WebSocketClass = globalThis.WebSocket,
      setTimeoutFn = globalThis.setTimeout,
      clearTimeoutFn = globalThis.clearTimeout,
      now = () => Date.now(),
      user = null,
      onUserChange = () => globalThis.location.reload(),
    } = {},
  ) {
    this.url = url;
    this.deps = { WebSocketClass, setTimeoutFn, clearTimeoutFn, now };
    this.user = user; // the id (UUID) of the user the page was rendered for; null: any
    this.onUserChange = onUserChange;
    this.handlers = new Map(); // stream -> Set of onUpdate
    this.listeners = new Map(); // event stream -> {onEvent, params}
    this.latest = new Map(); // stream -> the last data, for handlers subscribing later
    this.stateListeners = new Set();
    this.state = "idle"; // idle, connecting, open, lost, expired, closed
    this.socket = null;
    this.timer = null;
    this.attempts = 0;
    this.clockOffset = 0; // server clock minus browser clock in seconds, see the module comment
  }

  /** Call `onUpdate(data)` with the state of `stream` now and on every change. Returns a function that unsubscribes. */
  subscribe(stream, onUpdate) {
    let handlers = this.handlers.get(stream);
    if (!handlers) {
      handlers = new Set();
      this.handlers.set(stream, handlers);
      this.send({ type: "subscribe", streams: [stream] });
    } else if (this.latest.has(stream)) {
      onUpdate(this.latest.get(stream));
    }
    handlers.add(onUpdate);
    if (this.state === "idle") {
      this.connect();
    }
    return () => {
      handlers.delete(onUpdate);
      if (!handlers.size && this.handlers.get(stream) === handlers) {
        this.handlers.delete(stream);
        this.latest.delete(stream);
        this.send({ type: "unsubscribe", streams: [stream] });
      }
    };
  }

  /**
   * Call `onEvent(event, data)` for every event of the event stream `stream`, subscribed with `params` (e.g. {topics}).
   * Returns a function that unsubscribes.
   */
  listen(stream, onEvent, params = {}) {
    const listener = { onEvent, params };
    this.listeners.set(stream, listener);
    this.send({ type: "subscribe", streams: [stream], ...params });
    if (this.state === "idle") {
      this.connect();
    }
    return () => {
      if (this.listeners.get(stream) === listener) {
        this.listeners.delete(stream);
        this.send({ type: "unsubscribe", streams: [stream] });
      }
    };
  }

  /** Call `listener(state)` on every change of the connection: "open", "lost" or "expired". Returns a remover. */
  onState(listener) {
    this.stateListeners.add(listener);
    return () => this.stateListeners.delete(listener);
  }

  setState(state) {
    this.state = state;
    for (const listener of this.stateListeners) {
      listener(state);
    }
  }

  send(message) {
    if (this.socket?.readyState === OPEN) {
      this.socket.send(JSON.stringify(message));
    }
  }

  connect() {
    // plain calls: the browser's timers throw "Illegal invocation" as methods
    const { clearTimeoutFn, setTimeoutFn } = this.deps;
    clearTimeoutFn(this.timer);
    this.timer = null;
    this.state = "connecting";
    const socket = new this.deps.WebSocketClass(this.url);
    this.socket = socket;
    socket.addEventListener("open", () => {
      this.attempts = 0;
      if (this.handlers.size) {
        this.send({ type: "subscribe", streams: [...this.handlers.keys()] });
      }
      for (const [stream, { params }] of this.listeners) {
        this.send({ type: "subscribe", streams: [stream], ...params });
      }
      this.setState("open");
    });
    socket.addEventListener("message", (event) => this.socket === socket && this.receive(event));
    // An "error" is always followed by "close".
    socket.addEventListener("close", (event) => {
      if (this.socket !== socket) {
        return; // replaced or closed on purpose
      }
      this.socket = null;
      this.latest.clear();
      if (event.code === UNAUTHORIZED) {
        this.setState("expired");
        return;
      }
      const delay = Math.min(RECONNECT_MAX, RECONNECT_MIN * 2 ** this.attempts);
      this.attempts += 1;
      this.timer = setTimeoutFn(() => this.connect(), delay);
      this.setState("lost");
    });
  }

  receive(event) {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (typeof message?.time === "number") {
      this.clockOffset = message.time - this.deps.now() / 1000;
    }
    if (message?.type === "hello") {
      if (this.user !== null && message.user !== this.user) {
        this.close(); // nothing of the other user may be shown
        this.onUserChange();
      }
      return;
    }
    if (message?.type === "event") {
      this.listeners.get(message.stream)?.onEvent(message.event, message.data);
      return;
    }
    if (message?.type !== "update" || !this.handlers.has(message.stream)) {
      return; // an error message answers a request the page got wrong; the stream is just not updated
    }
    this.latest.set(message.stream, message.data);
    for (const handler of this.handlers.get(message.stream)) {
      handler(message.data);
    }
  }

  /** Connect at once unless the socket is open or connecting, e.g. when the browser is online again. */
  reconnect() {
    if (this.state !== "open" && this.state !== "connecting" && this.state !== "closed") {
      this.connect();
    }
  }

  /**
   * Replace the connection now, e.g. after the session key changed (a new password): the server closes the connection
   * of the old key. The old socket is closed without reporting it.
   */
  renew() {
    if (this.state === "closed") {
      return;
    }
    const old = this.socket;
    this.connect();
    old?.close();
  }

  /** Close the socket for good. */
  close() {
    const { clearTimeoutFn } = this.deps;
    clearTimeoutFn(this.timer);
    this.state = "closed";
    const socket = this.socket;
    this.socket = null;
    socket?.close();
  }
}

let shared = null;

/**
 * The socket of the page, created on the first call from the URL in the data-socket-url attribute (the header), for the
 * user in its data-user attribute.
 * Returns null on pages without it, e.g. the login page.
 */
export function sharedSocket(doc = globalThis.document, options = {}) {
  if (!shared) {
    const dataset = doc?.querySelector("[data-socket-url]")?.dataset;
    if (dataset?.socketUrl) {
      shared = new LiveSocket(socketUrl(dataset.socketUrl, options.loc), { user: dataset.user ?? null, ...options });
    }
  }
  return shared;
}

/** Forget the shared socket (tests). */
export function resetSharedSocket() {
  shared?.close();
  shared = null;
}
