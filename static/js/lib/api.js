/**
 * Small wrapper around fetch() for the Kraken JSON API.
 *
 * Errors of the API are returned as {"error": message, "details": ...}; they are raised as ApiError. A 401 means
 * the session expired: callers may use `loginRedirect()` to send the user back to the login page.
 */

export class ApiError extends Error {
  constructor(message, status, details = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.details = details;
  }
}

/** Read Django's CSRF token from the csrftoken cookie. */
export function csrfToken(doc = globalThis.document) {
  const match = /(?:^|;\s*)csrftoken=([^;]+)/.exec(doc.cookie);
  return match ? decodeURIComponent(match[1]) : "";
}

async function parse(response) {
  if (response.status === 204) {
    return null;
  }
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!response.ok) {
    const message = data && data.error ? data.error : `Request failed (${response.status})`;
    throw new ApiError(message, response.status, data ? (data.details ?? null) : null);
  }
  return data;
}

/** GET a JSON document. */
export async function getJSON(url, { fetchFn = globalThis.fetch } = {}) {
  const response = await fetchFn(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
  return parse(response);
}

/** Send a JSON body with POST, PUT, PATCH or DELETE. The CSRF token is added automatically. */
export async function sendJSON(url, method, body = undefined, { fetchFn = globalThis.fetch, doc = globalThis.document } = {}) {
  const headers = { Accept: "application/json", "X-CSRFToken": csrfToken(doc) };
  const init = { method, headers, credentials: "same-origin" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetchFn(url, init);
  return parse(response);
}

/** Navigate to the login page and return here afterwards. */
export function loginRedirect(loc = globalThis.location) {
  loc.assign(`/accounts/login/?next=${encodeURIComponent(loc.pathname + loc.search)}`);
}
