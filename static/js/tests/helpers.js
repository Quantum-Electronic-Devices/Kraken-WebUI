/** Test helpers: fake fetch responses, sockets, windows and locations, and the events of a user. */

export function jsonResponse(data, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => (data === undefined ? "" : typeof data === "string" ? data : JSON.stringify(data)),
  };
}

/** A fetch() stub answering from a map of url -> data (or function(url, init) -> response). Records calls. */
export function fakeFetch(routes) {
  const calls = [];
  const fn = async (url, init = {}) => {
    calls.push({ url, init });
    const key = Object.keys(routes).find((route) => url === route || url.startsWith(`${route}?`));
    if (key === undefined) {
      return jsonResponse({ error: "not found" }, 404);
    }
    const route = routes[key];
    return typeof route === "function" ? route(url, init) : jsonResponse(route);
  };
  fn.calls = calls;
  return fn;
}

export const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

/** Click an element. */
export const click = (el) => el.dispatchEvent(new Event("click", { bubbles: true }));

/** Type `value` into an input: set it and send the input event. */
export function type(input, value) {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

/**
 * A stand-in for window.location at `pathname`: `assigned` lists the URLs the page navigated to, `replaced` those that
 * took the place of the page in the history.
 */
export function fakeLocation(pathname = "/") {
  const location = { pathname, search: "", assigned: [], replaced: [] };
  location.assign = (url) => location.assigned.push(url);
  location.replace = (url) => location.replaced.push(url);
  return location;
}

/**
 * A stand-in for window.history that changes `location` (e.g. of fakeLocation) like the browser: `urls` lists the URLs
 * that replaced the current one.
 */
export function fakeHistory(location) {
  return {
    urls: [],
    replaceState(state, title, url) {
      this.urls.push(url);
      const { pathname, search } = new URL(url, "http://localhost");
      Object.assign(location, { pathname, search });
    },
  };
}

/** A stand-in for window: `handlers` lists the [name, listener] added, `fire(name)` calls the listeners of an event. */
export function fakeWindow() {
  return {
    handlers: [],
    addEventListener(name, fn) {
      this.handlers.push([name, fn]);
    },
    fire(name) {
      for (const [type, fn] of this.handlers) {
        if (type === name) {
          fn();
        }
      }
    },
  };
}

/** A WebSocket stub: tests open, close and push messages with `open()`, `serverClose(code)` and `push(message)`. */
export class FakeWebSocket {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.listeners = {};
    this.sent = [];
    this.closed = false;
    FakeWebSocket.instances.push(this);
  }

  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }

  emit(type, event = {}) {
    for (const fn of this.listeners[type] ?? []) {
      fn(event);
    }
  }

  /** The JSON messages sent by the page. */
  get messages() {
    return this.sent.map((text) => JSON.parse(text));
  }

  send(text) {
    this.sent.push(text);
  }

  open() {
    this.readyState = 1;
    this.emit("open");
  }

  /** Send a message to the page; an object is sent as JSON, a string as is. */
  push(message) {
    this.emit("message", { data: typeof message === "string" ? message : JSON.stringify(message) });
  }

  /** The server or the network closes the connection. */
  serverClose(code = 1006) {
    this.readyState = 3;
    this.emit("close", { code });
  }

  close() {
    this.closed = true;
    this.readyState = 3;
  }
}

/**
 * A stand-in for the LiveSocket of a page: `update(stream, data)` calls the subscribers, `emit(stream, event, data)`
 * the listener of an event stream and `setState(state)` the state listeners. Records the subscriptions.
 */
export class FakeLiveSocket {
  constructor(state = "open") {
    this.handlers = new Map();
    this.listeners = new Map(); // event stream -> {onEvent, params}
    this.listens = []; // [stream, params] of every listen()
    this.stateListeners = new Set();
    this.reconnects = 0;
    this.state = state;
  }

  listen(stream, onEvent, params = {}) {
    const listener = { onEvent, params };
    this.listeners.set(stream, listener);
    this.listens.push([stream, params]);
    return () => {
      if (this.listeners.get(stream) === listener) {
        this.listeners.delete(stream);
      }
    };
  }

  /** Send an event of an event stream to its listener. */
  emit(stream, event, data) {
    this.listeners.get(stream)?.onEvent(event, data);
  }

  subscribe(stream, onUpdate) {
    if (!this.handlers.has(stream)) {
      this.handlers.set(stream, new Set());
    }
    this.handlers.get(stream).add(onUpdate);
    return () => this.handlers.get(stream).delete(onUpdate);
  }

  /** The streams with at least one subscriber. */
  get streams() {
    return [...this.handlers].filter(([, handlers]) => handlers.size).map(([stream]) => stream);
  }

  update(stream, data) {
    return Promise.all([...(this.handlers.get(stream) ?? [])].map((handler) => handler(data)));
  }

  onState(listener) {
    this.stateListeners.add(listener);
    return () => this.stateListeners.delete(listener);
  }

  setState(state) {
    this.state = state;
    for (const listener of [...this.stateListeners]) {
      listener(state);
    }
  }

  reconnect() {
    this.reconnects += 1;
  }

  renew() {
    this.renewals = (this.renewals ?? 0) + 1;
  }
}

/**
 * The change stream "config-changes" of a FakeLiveSocket, driven like an event source: `emit("change", data)` sends an
 * event, `emit("error")` loses the connection and `emit("open")` opens it, also the first time.
 */
export function changeStream(socket) {
  return {
    emit(type, data) {
      if (type === "error") {
        socket.setState("lost");
      } else if (type === "open") {
        socket.setState("open");
        socket.emit("config-changes", "status", { live: true }); // the answer to the subscription
      } else {
        socket.emit("config-changes", type, data);
      }
    },
    /** Whether the page follows the changes. */
    get subscribed() {
      return socket.listeners.has("config-changes");
    },
  };
}

/** What csrfToken() reads of a document: the CSRF cookie and its name, see templates/base.html. */
export const csrfDocument = (token) => ({
  documentElement: { dataset: { csrfCookie: "kraken_1f3a09bc_csrftoken" } },
  cookie: `kraken_1f3a09bc_csrftoken=${token}`,
});
