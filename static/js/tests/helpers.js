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
