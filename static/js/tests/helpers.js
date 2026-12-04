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
