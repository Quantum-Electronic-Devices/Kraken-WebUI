/** Helpers of the tests of the users page (pages/admin_users.js). */

import { mount } from "../pages/admin_users.js";
import { ADMIN_ID, USERS_URL, data } from "./admin_fixtures.js";
import { FakeLiveSocket, fakeLocation, jsonResponse } from "./helpers.js";

/** The data of the stream "users": the users and their last change. */
export function stream(users, updated_at = null, updated_by = null) {
  return { users, updated_at, updated_by };
}

/** The server-rendered mount element, with the "Live" line if `line`. */
export function page(line = false) {
  document.body.replaceChildren();
  if (line) {
    const el = document.createElement("p");
    el.id = "live-line";
    el.textContent = "Live";
    document.body.append(el);
  }
  const root = document.createElement("div");
  root.id = "admin-users";
  Object.assign(root.dataset, {
    usersUrl: USERS_URL,
    settingsPageUrl: "/admin/settings/",
    usersPageUrl: "/admin/users/",
    homeUrl: "/",
    userCount: "4",
    currentUserId: ADMIN_ID,
  });
  document.body.append(root);
  return root;
}

/**
 * A fake users API. `answers` maps "METHOD url" to a response or a function(body) -> response; unanswered PATCH
 * requests return the user with the changes applied.
 */
export function api(answers = {}) {
  const users = data().users;
  const calls = [];
  const fn = async (url, init = {}) => {
    const method = init.method ?? "GET";
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ method, url, body, ifMatch: init.headers?.["If-Match"] });
    const answer = answers[`${method} ${url}`];
    if (answer !== undefined) {
      return typeof answer === "function" ? answer(body) : answer;
    }
    if (method === "GET" && url === USERS_URL) {
      return jsonResponse(users);
    }
    const user = users.find((item) => `${USERS_URL}${item.id}/` === url);
    if (method === "PATCH" && user) {
      const { password, ...changes } = body;
      return jsonResponse({ ...user, ...changes });
    }
    if (method === "DELETE" && user) {
      return jsonResponse(undefined, 204);
    }
    return jsonResponse({ error: "not found" }, 404);
  };
  fn.calls = calls;
  return fn;
}

export const deps = (fetchFn, extra = {}) => ({
  fetchFn,
  location: fakeLocation("/admin/users/"),
  confirmDelete: async () => [],
  document: { cookie: "kraken_csrftoken=t" },
  window: { addEventListener: () => {} },
  ...extra,
});
export const row = (root, id) => root.querySelector(`tr[data-user-id="${id}"]`);
export const detail = (root, id) => root.querySelector(`tr[data-detail-of="${id}"]`);
export const select = (root, id) => row(root, id).querySelector("select");
export const choose = (root, id, role) => {
  const el = select(root, id);
  el.value = role;
  el.dispatchEvent(new Event("change"));
};
export const conflict = (message) => jsonResponse({ error: message }, 409);

/** Mount with a fake socket and the real document (for the focus); `fetchFn` defaults to the fake API. */
export async function live({ fetchFn = api(), line = false } = {}) {
  const root = page(line);
  const socket = new FakeLiveSocket();
  const handlers = [];
  const win = { addEventListener: (name, fn) => handlers.push([name, fn]) };
  const state = await mount(
    root,
    deps(fetchFn, { socket, window: win, document, now: () => new Date("2026-12-15T13:05:00") }),
  );
  const leave = () => handlers.filter(([name]) => name === "beforeunload").forEach(([, fn]) => fn());
  return { root, state, socket, leave, fetchFn };
}
/** The users of the fixture with `changes` applied to the user with `id`. */
export const changed = (id, changes, users = data().users) =>
  users.map((user) => (user.id === id ? { ...user, ...changes } : user));
export const editInputs = (root, id) => detail(root, id).querySelectorAll("form.admin-edit input");
const type = (input, value) => {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
};
