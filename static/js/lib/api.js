/**
 * Small wrapper around fetch() for the Kraken JSON API.
 *
 * Errors of the API are returned as {"error": message, "details": ...}; they are raised as ApiError. A 401 means the
 * session expired: callers may use `handleAuthError()` or `loginRedirect()` to send the user back to the login page.
 */

export class ApiError extends Error {
  /** `fromApi` is true if the body was a JSON error of the Kraken API (not e.g. a proxy error page). */
  constructor(message, status, details = null, fromApi = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.details = details;
    this.fromApi = fromApi;
  }
}

/**
 * Read Django's CSRF token from the CSRF cookie. Its name (CSRF_COOKIE_NAME) is Kraken's own, so the csrftoken cookie
 * of another Django site on the same host cannot shadow it. Below a sub-path it has another name than at the root of
 * the host, whose cookies can be read there, too (see config/settings.py).
 */
export function csrfToken(doc = globalThis.document) {
  const match =
    /(?:^|;\s*)kraken_path_csrftoken=([^;]+)/.exec(doc.cookie) ?? /(?:^|;\s*)kraken_csrftoken=([^;]+)/.exec(doc.cookie);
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
    throw new ApiError(message, response.status, data ? (data.details ?? null) : null, Boolean(data && data.error));
  }
  return data;
}

/** GET a JSON document. `headers` are added to the request. */
export async function getJSON(url, { fetchFn = globalThis.fetch, headers = {} } = {}) {
  const response = await fetchFn(url, {
    headers: { Accept: "application/json", ...headers },
    credentials: "same-origin",
  });
  return parse(response);
}

/**
 * Send a JSON body with POST, PUT, PATCH or DELETE. The CSRF token is added automatically; `headers` (e.g.
 * {"If-Match": '"<revision>"'}) are added to the request.
 */
export async function sendJSON(
  url,
  method,
  body = undefined,
  { fetchFn = globalThis.fetch, doc = globalThis.document, headers: extra = {} } = {},
) {
  const headers = { Accept: "application/json", ...extra, "X-CSRFToken": csrfToken(doc) };
  const init = { method, headers, credentials: "same-origin" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetchFn(url, init);
  return parse(response);
}

/**
 * POST a file (a File or Blob) as it is, so that the server gets its bytes unchanged. The CSRF token is added
 * automatically.
 */
export async function postFile(url, file, { fetchFn = globalThis.fetch, doc = globalThis.document } = {}) {
  const headers = {
    Accept: "application/json",
    "Content-Type": "application/octet-stream",
    "X-CSRFToken": csrfToken(doc),
  };
  const response = await fetchFn(url, { method: "POST", headers, credentials: "same-origin", body: file });
  return parse(response);
}

/**
 * GET a file to save: {blob, filename}, with the name the server gives it (`Content-Disposition`), else `fallback`.
 * An error of the API is raised as ApiError.
 */
export async function getFile(url, fallback, { fetchFn = globalThis.fetch } = {}) {
  const response = await fetchFn(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
  if (!response.ok) {
    return parse(response);
  }
  const named = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "");
  return { blob: await response.blob(), filename: named ? named[1] : fallback };
}

/** The `If-Match` header of a change based on `revision`; none without a revision. */
export function ifMatch(revision) {
  return revision ? { "If-Match": `"${revision}"` } : {};
}

/**
 * The URL of the login page, returning to the current page afterwards. The page names it in `data-login-url` of
 * `<body>` (base.html), so that it includes the sub-path the web interface may be served from (KRAKEN_URL_PREFIX).
 */
export function loginUrl(loc, doc = globalThis.document) {
  const login = doc.body?.dataset.loginUrl || "/accounts/login/";
  return `${login}?next=${encodeURIComponent(loc.pathname + loc.search)}`;
}

/** Navigate to the login page and return here afterwards. */
export function loginRedirect(loc = globalThis.location) {
  loc.assign(loginUrl(loc));
}

/**
 * Send the user to the login page if the session expired, and to the profile page if the user must change the
 * password an admin set first (a 403 that names the page, see core.middleware.PasswordChangeMiddleware). Returns true
 * if the error was handled.
 */
export function handleAuthError(error, loc) {
  if (!(error instanceof ApiError)) {
    return false;
  }
  if (error.status === 401) {
    loginRedirect(loc);
    return true;
  }
  const passwordChangeUrl = error.status === 403 ? error.details?.password_change_url : null;
  if (passwordChangeUrl) {
    loc.assign(passwordChangeUrl);
    return true;
  }
  return false;
}
