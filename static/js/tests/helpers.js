/** Test helpers: fake fetch responses. */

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

/** An EventSource stub: tests emit events with `emit(type, data)`. All instances are recorded. */
export class FakeEventSource {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.listeners = {};
    this.closed = false;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }

  /** Dispatch an event; `data` is sent as JSON, a string as is. */
  emit(type, data) {
    const event = data === undefined ? {} : { data: typeof data === "string" ? data : JSON.stringify(data) };
    for (const fn of this.listeners[type] ?? []) {
      fn(event);
    }
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }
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

/** A stand-in for the LiveSocket of a page: `update(stream, data)` calls the subscribers. Records the subscriptions. */
export class FakeLiveSocket {
  constructor() {
    this.handlers = new Map();
    this.stateListeners = [];
    this.reconnects = 0;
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
    this.stateListeners.push(listener);
  }

  setState(state) {
    for (const listener of this.stateListeners) {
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
