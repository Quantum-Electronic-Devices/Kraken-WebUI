import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { LIVE_HINT, autoMount, mount } from "../pages/admin_users.js";
import { formatDateTime } from "../lib/format.js";
import { LOST_REASON } from "../lib/live_line.js";
import { PASSWORD_EMPTY } from "../lib/password_dialog.js";
import { ADMIN_ID, EDITOR_ID, OLD_ID, VIEWER_ID, USERS_URL, data } from "./admin_fixtures.js";
import { FakeLiveSocket, click, fakeLocation, jsonResponse, tick } from "./helpers.js";

/** The server-rendered mount element, with the "Live" line if `line`. */
/** The data of the stream "users": the users and their last change. */
function stream(users, updated_at = null, updated_by = null) {
  return { users, updated_at, updated_by };
}

function page(line = false) {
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
function api(answers = {}) {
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

const deps = (fetchFn, extra = {}) => ({
  fetchFn,
  location: fakeLocation("/admin/users/"),
  confirm: () => true,
  document: { cookie: "kraken_csrftoken=t" },
  window: { addEventListener: () => {} },
  ...extra,
});
const row = (root, id) => root.querySelector(`tr[data-user-id="${id}"]`);
const detail = (root, id) => root.querySelector(`tr[data-detail-of="${id}"]`);
const select = (root, id) => row(root, id).querySelector("select");
const choose = (root, id, role) => {
  const el = select(root, id);
  el.value = role;
  el.dispatchEvent(new Event("change"));
};
const conflict = (message) => jsonResponse({ error: message }, 409);

describe("admin users page", () => {
  it("renders the role cards, the users and the single-admin notice", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    assert.equal(root.querySelectorAll(".admin-role").length, 3);
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .table__title")].map((el) => el.textContent),
      ["bob", "dave", "alice", "carol"],
    );
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .admin-email")].map((el) => el.textContent),
      ["bob@example.com", "–", "alice@example.com", "–"],
    );
    assert.equal(
      [...root.querySelectorAll("thead th")].map((el) => el.textContent).join("|"),
      "User|Email|Role|Active|Last sign-in|Actions",
    );
    assert.equal(row(root, ADMIN_ID).querySelector(".admin-you").textContent, "you");
    assert.equal(select(root, ADMIN_ID).disabled, true);
    assert.equal(row(root, OLD_ID).className, "is-disabled");
    assert.match(root.querySelector(".admin-notice").textContent, /alice is the only admin/);
    assert.equal(root.querySelector(".tabs__tab[aria-current=page]").textContent, "Users and roles 4");
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.unsaved.textContent, "");
    assert.equal(state.hasChanges(), false);
  });

  it("stages role changes and saves them per user", async () => {
    const root = page();
    const fetchFn = api({ [`PATCH ${USERS_URL}${EDITOR_ID}/`]: conflict("Cannot demote 'bob'.") });
    const state = await mount(root, deps(fetchFn));
    choose(root, VIEWER_ID, "editor");
    assert.match(select(root, VIEWER_ID).className, /admin-select--changed/);
    assert.equal(select(root, VIEWER_ID).title, "Changed from Viewer, not saved yet");
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    assert.equal(state.saveButton.disabled, false);
    choose(root, EDITOR_ID, "viewer");
    choose(root, OLD_ID, "editor");
    choose(root, OLD_ID, "viewer");
    assert.equal(state.unsaved.textContent, "2 unsaved changes");
    assert.equal(state.hasChanges(), true);
    assert.equal(fetchFn.calls.length, 1);
    click(state.saveButton);
    await tick();
    await tick();
    const patches = fetchFn.calls.filter((call) => call.method === "PATCH");
    assert.deepEqual(
      patches.map((call) => [call.url, call.body]),
      [
        [`${USERS_URL}${VIEWER_ID}/`, { role: "editor" }],
        [`${USERS_URL}${EDITOR_ID}/`, { role: "viewer" }],
      ],
    );
    assert.equal(state.status.textContent, "1 role saved");
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    assert.equal(select(root, VIEWER_ID).value, "editor");
    assert.doesNotMatch(select(root, VIEWER_ID).className, /changed/);
    assert.match(select(root, EDITOR_ID).className, /changed/);
    assert.equal(detail(root, EDITOR_ID).textContent, "Cannot demote 'bob'.");
    // Changing the role again clears the error of the row
    choose(root, EDITOR_ID, "editor");
    assert.equal(detail(root, EDITOR_ID), null);
    assert.equal(await state.save(), 0);
    assert.equal(state.status.textContent, "");
  });

  it("keeps staged roles while acting immediately on other users", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    choose(root, VIEWER_ID, "admin");
    click(row(root, EDITOR_ID).querySelector(".admin-action--active"));
    await tick();
    assert.equal(row(root, EDITOR_ID).className, "is-disabled");
    assert.equal(row(root, EDITOR_ID).querySelector(".admin-action--active").textContent, "Reactivate");
    assert.equal(state.status.textContent, "bob deactivated");
    assert.equal(select(root, VIEWER_ID).value, "admin");
    await state.setActive(
      data().users.find((user) => user.id === OLD_ID),
      true,
    );
    assert.equal(row(root, OLD_ID).className, "");
    assert.equal(state.status.textContent, "dave reactivated");
  });

  it("shows refusals of immediate actions on the row", async () => {
    const root = page();
    const location = fakeLocation("/admin/users/");
    const fetchFn = api({
      [`PATCH ${USERS_URL}${EDITOR_ID}/`]: conflict("Refused."),
      [`DELETE ${USERS_URL}${EDITOR_ID}/`]: conflict("Cannot delete."),
      [`PATCH ${USERS_URL}${VIEWER_ID}/`]: jsonResponse({ error: "Authentication required." }, 401),
      [`DELETE ${USERS_URL}${VIEWER_ID}/`]: jsonResponse({ error: "Authentication required." }, 401),
    });
    const state = await mount(root, deps(fetchFn, { location }));
    const [editor, , , student] = state.users;
    await state.setActive(editor, false);
    assert.equal(detail(root, EDITOR_ID).textContent, "Refused.");
    assert.equal(await state.remove(editor), false);
    assert.equal(detail(root, EDITOR_ID).textContent, "Cannot delete.");
    await state.setActive(student, false);
    assert.equal(await state.remove(student), false);
    assert.equal(detail(root, VIEWER_ID), null);
    choose(root, VIEWER_ID, "editor");
    assert.equal(await state.save(), 0);
    assert.equal(location.assigned.length, 3);
    assert.equal(state.unsaved.textContent, "1 unsaved change");
  });

  it("deletes users after confirmation", async () => {
    const root = page();
    const questions = [];
    let answer = false;
    const fetchFn = api();
    const state = await mount(root, deps(fetchFn, { confirm: (text) => (questions.push(text), answer) }));
    choose(root, VIEWER_ID, "editor");
    click(row(root, VIEWER_ID).querySelector(".admin-action--delete"));
    assert.deepEqual(questions, ["Delete the user carol? This cannot be undone."]);
    assert.equal(fetchFn.calls.length, 1);
    answer = true;
    assert.equal(await state.remove(state.users[3]), true);
    assert.equal(row(root, VIEWER_ID), null);
    assert.equal(state.status.textContent, "carol deleted");
    assert.equal(state.unsaved.textContent, "");
    assert.equal(root.querySelector(".tabs__tab[aria-current=page] .count").textContent, "3");
  });

  it("sets passwords inline", async () => {
    const root = page();
    const location = fakeLocation("/admin/users/");
    const weak = data().password_422;
    let next = jsonResponse(weak.body, weak.status);
    const fetchFn = api({ [`PATCH ${USERS_URL}${EDITOR_ID}/`]: () => next });
    const state = await mount(root, deps(fetchFn, { location }));
    click(row(root, EDITOR_ID).querySelector(".admin-action--password"));
    const form = detail(root, EDITOR_ID).querySelector("form");
    assert.equal(document.activeElement, form.querySelector("input"));
    form.querySelector("input").value = "short";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    await tick();
    assert.equal(
      form.querySelector(".field__error").textContent,
      "This password is too short. It must contain at least 8 characters.",
    );
    const editor = state.users[0];
    next = jsonResponse({ error: "The user is invalid.", details: { email: ["Bad."] } }, 422);
    assert.deepEqual(await state.setPassword(editor, "x"), ["The user is invalid."]);
    next = jsonResponse({ error: "Authentication required." }, 401);
    assert.deepEqual(await state.setPassword(editor, "x"), []);
    assert.equal(location.assigned.length, 1);
    next = jsonResponse(editor);
    assert.deepEqual(await state.setPassword(editor, "a-long-new-password"), []);
    assert.equal(detail(root, EDITOR_ID), null);
    assert.equal(state.status.textContent, "Password of bob changed");
    assert.deepEqual(fetchFn.calls.at(-1).body, { password: "a-long-new-password" });
    // The own password and cancelling
    click(row(root, ADMIN_ID).querySelector(".admin-action--password"));
    assert.ok(detail(root, ADMIN_ID).querySelector("form"));
    click(detail(root, ADMIN_ID).querySelector("button[type=button]"));
    assert.equal(detail(root, ADMIN_ID), null);
  });

  it("edits the name and email address inline", async () => {
    const root = page();
    const location = fakeLocation("/admin/users/");
    const taken = data().email_422;
    let next = jsonResponse(taken.body, taken.status);
    const fetchFn = api({ [`PATCH ${USERS_URL}${VIEWER_ID}/`]: () => next });
    const state = await mount(root, deps(fetchFn, { location }));
    // The edit and the password form of a user replace each other
    click(row(root, VIEWER_ID).querySelector(".admin-action--password"));
    click(row(root, VIEWER_ID).querySelector(".admin-action--edit"));
    assert.equal(root.querySelector(".admin-password:not(.admin-edit)"), null);
    const form = detail(root, VIEWER_ID).querySelector("form.admin-edit");
    const [username, name, email] = form.querySelectorAll("input");
    assert.equal(document.activeElement, username);
    assert.equal(username.value, "carol");
    assert.equal(name.value, "Carol Clark");
    email.value = "BOB@example.com";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    await tick();
    assert.equal(
      form.querySelector('[data-error-of="email"]').textContent,
      "The email address is already used by 'bob'.",
    );
    assert.equal(email.getAttribute("aria-invalid"), "true");
    // Only the changed field is sent: the name is not split again
    assert.deepEqual(fetchFn.calls.at(-1).body, { email: "BOB@example.com" });
    const student = state.users[3];
    next = jsonResponse({ error: "The user is invalid." }, 422);
    assert.equal(await state.saveDetails(student, {}), "The user is invalid.");
    next = jsonResponse({ error: "Server error" }, 500);
    assert.equal(await state.saveDetails(student, {}), "Server error");
    next = jsonResponse({ error: "Authentication required." }, 401);
    assert.deepEqual(await state.saveDetails(student, {}), {});
    assert.equal(location.assigned.length, 1);
    next = jsonResponse({ ...student, email: "carol@example.com" });
    assert.equal(await state.saveDetails(student, { email: "carol@example.com" }), null);
    assert.equal(detail(root, VIEWER_ID), null);
    assert.equal(row(root, VIEWER_ID).querySelector(".admin-email").textContent, "carol@example.com");
    assert.equal(state.status.textContent, "carol saved");
    // Opening the password form closes the edit form, cancelling closes it
    state.openEdit(student);
    state.openPassword(student);
    assert.equal(root.querySelector(".admin-edit"), null);
    state.openEdit(student);
    click(detail(root, VIEWER_ID).querySelector("button[type=button]"));
    assert.equal(detail(root, VIEWER_ID), null);
  });

  it("renames users inline, and shows a taken username on its field", async () => {
    const root = page();
    let next = jsonResponse(
      { error: "The user is invalid.", details: { username: ["A user named 'bob' already exists."] } },
      422,
    );
    const fetchFn = api({
      [`PATCH ${USERS_URL}${VIEWER_ID}/`]: (body) =>
        next ?? jsonResponse({ ...state.users.find((user) => user.id === VIEWER_ID), ...body }),
    });
    const state = await mount(root, deps(fetchFn));
    click(row(root, VIEWER_ID).querySelector(".admin-action--edit"));
    let form = detail(root, VIEWER_ID).querySelector("form.admin-edit");
    let [username] = form.querySelectorAll("input");
    username.value = " bob ";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    await tick();
    assert.deepEqual(fetchFn.calls.at(-1).body, { username: "bob" });
    assert.equal(form.querySelector('[data-error-of="username"]').textContent, "A user named 'bob' already exists.");
    assert.equal(username.getAttribute("aria-invalid"), "true");
    assert.ok(detail(root, VIEWER_ID), "the form stays open");
    // Another name is saved: the row shows it, in the order of the usernames
    next = null;
    username.value = "frank";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    await tick();
    assert.deepEqual(fetchFn.calls.at(-1).body, { username: "frank" });
    assert.equal(detail(root, VIEWER_ID), null);
    assert.equal(state.status.textContent, "carol renamed to frank");
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .table__title")].map((el) => el.textContent),
      ["alice", "bob", "dave", "frank"],
    );
    // The form opens with the new name; the unchanged name is not sent
    click(row(root, VIEWER_ID).querySelector(".admin-action--edit"));
    form = detail(root, VIEWER_ID).querySelector("form.admin-edit");
    [username] = form.querySelectorAll("input");
    assert.equal(username.value, "frank");
    assert.equal(
      await state.saveDetails(
        state.users.find((user) => user.username === "frank"),
        { username: "frank", email: "" },
      ),
      null,
    );
    assert.deepEqual(fetchFn.calls.at(-1).body, {});
    assert.equal(state.status.textContent, "frank saved");
  });

  it("creates users", async () => {
    const root = page();
    const invalid = data().create_422;
    const duplicate = data().create_409;
    const answers = [
      jsonResponse(invalid.body, invalid.status),
      jsonResponse(duplicate.body, duplicate.status),
      jsonResponse({ error: "Invalid." }, 422),
      jsonResponse({ error: "Server error" }, 500),
      jsonResponse({ error: "Authentication required." }, 401),
      jsonResponse(data().created, 201),
    ];
    const fetchFn = api({ [`POST ${USERS_URL}`]: () => answers.shift() });
    const location = fakeLocation("/admin/users/");
    const state = await mount(root, deps(fetchFn, { location }));
    const user = { username: "erin", first_name: "Erin", last_name: "Evans", role: "editor", password: "pw" };
    assert.deepEqual(await state.create(user), invalid.body.details);
    assert.deepEqual(await state.create(user), { username: ["A user named 'bob' already exists."] });
    assert.equal(await state.create(user), "Invalid.");
    assert.equal(await state.create(user), "Server error");
    assert.deepEqual(await state.create(user), {});
    assert.equal(location.assigned.length, 1);
    assert.equal(await state.create(user), null);
    assert.deepEqual(fetchFn.calls.at(-1).body, user);
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .table__title")].map((el) => el.textContent),
      ["alice", "bob", "carol", "dave", "erin"],
    );
    assert.equal(root.querySelector(".tabs__tab[aria-current=page] .count").textContent, "5");
    assert.ok(state.panel.el.isConnected);
  });

  it("asks for the password before saving the own demotion, and leaves the page once saved", async () => {
    const root = page();
    const location = fakeLocation("/admin/users/");
    // bob is an admin too: the own role can be changed
    const users = data().users.map((user) => (user.id === EDITOR_ID ? { ...user, role: "admin" } : user));
    const wrong = {
      error: "The password is not correct.",
      details: { current_password: ["The password is not correct."] },
    };
    let own = () => jsonResponse(wrong, 422);
    const fetchFn = api({
      [`GET ${USERS_URL}`]: jsonResponse(users),
      [`PATCH ${USERS_URL}${ADMIN_ID}/`]: (body) => own(body),
    });
    const state = await mount(root, deps(fetchFn, { location }));
    const dialog = state.ownDialog;
    const patches = () => fetchFn.calls.filter((call) => call.method === "PATCH");
    assert.equal(select(root, ADMIN_ID).disabled, false);
    assert.equal(select(root, ADMIN_ID).title, "");
    assert.equal(root.querySelector(".admin-notice"), null);
    choose(root, ADMIN_ID, "editor");
    choose(root, VIEWER_ID, "editor");
    click(state.saveButton);
    // Nothing is sent before the password is given
    assert.equal(patches().length, 0);
    assert.ok(dialog.el.hasAttribute("open"));
    assert.equal(await dialog.confirm(new Event("submit")), null);
    assert.equal(dialog.error.textContent, PASSWORD_EMPTY);
    assert.equal(patches().length, 0);
    // A wrong password: the other roles are saved, the own one last; the dialog stays open with the error
    dialog.input.value = "wrong";
    assert.equal(await dialog.confirm(new Event("submit")), null);
    assert.deepEqual(
      patches().map((call) => [call.url, call.body]),
      [
        [`${USERS_URL}${VIEWER_ID}/`, { role: "editor" }],
        [`${USERS_URL}${ADMIN_ID}/`, { role: "editor", current_password: "wrong" }],
      ],
    );
    assert.ok(dialog.el.hasAttribute("open"));
    assert.equal(dialog.error.textContent, "The password is not correct.");
    assert.equal(detail(root, ADMIN_ID), null);
    assert.equal(state.status.textContent, "1 role saved");
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    assert.equal(document.body.dataset.leaving, undefined);
    // Another refusal closes the dialog and is shown on the row; the role stays staged
    own = () => conflict("Cannot demote 'alice': it is the last active administrator.");
    dialog.input.value = "secret";
    assert.equal(await dialog.confirm(new Event("submit")), 0);
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.match(detail(root, ADMIN_ID).textContent, /last active administrator/);
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    // Cancel keeps the staged role, too
    click(state.saveButton);
    click(dialog.cancelButton);
    assert.equal(dialog.el.hasAttribute("open"), false);
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    // Saved: no admin anymore, the page goes to the start page without asking to keep changes
    own = (body) => jsonResponse({ ...users.find((user) => user.id === ADMIN_ID), role: body.role });
    click(state.saveButton);
    dialog.input.value = "secret";
    assert.equal(await dialog.confirm(new Event("submit")), 1);
    assert.deepEqual(patches().at(-1).body, { role: "editor", current_password: "secret" });
    assert.deepEqual(location.assigned, ["/"]);
    assert.equal(document.body.dataset.leaving, "true");
    assert.equal(state.hasChanges(), false);
    assert.equal(dialog.el.hasAttribute("open"), false);
    delete document.body.dataset.leaving;
  });

  it("handles loading errors", async () => {
    const root = page();
    assert.equal(
      await mount(
        root,
        deps(async () => jsonResponse({ error: "Only administrators may use the admin settings." }, 403)),
      ),
      null,
    );
    assert.equal(root.querySelector(".alert--error").textContent, "Only administrators may use the admin settings.");
    const location = fakeLocation("/admin/users/");
    assert.equal(
      await mount(
        page(),
        deps(async () => jsonResponse({ error: "Authentication required." }, 401), { location }),
      ),
      null,
    );
    assert.equal(location.assigned.length, 1);
  });

  it("mounts automatically only when the element is present", async () => {
    assert.equal(autoMount({ getElementById: () => null }), null);
    document.body.replaceChildren();
    assert.equal(autoMount(undefined), null);
    const original = globalThis.fetch;
    globalThis.fetch = api();
    try {
      page();
      const state = await autoMount(document);
      assert.equal(state.users.length, 4);
    } finally {
      globalThis.fetch = original;
    }
  });

  describe("live", () => {
    /** Mount with a fake socket and the real document (for the focus); `fetchFn` defaults to the fake API. */
    async function live({ fetchFn = api(), line = false } = {}) {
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
    const changed = (id, changes, users = data().users) =>
      users.map((user) => (user.id === id ? { ...user, ...changes } : user));
    const editInputs = (root, id) => detail(root, id).querySelectorAll("form.admin-edit input");
    const type = (input, value) => {
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };

    it("drops the staged own role once no other active admin is left", async () => {
      const twoAdmins = changed(EDITOR_ID, { role: "admin" });
      const { root, state, socket } = await live({ fetchFn: api({ [`GET ${USERS_URL}`]: jsonResponse(twoAdmins) }) });
      choose(root, ADMIN_ID, "viewer");
      assert.equal(state.unsaved.textContent, "1 unsaved change");
      socket.update("users", stream(data().users));
      assert.equal(state.unsaved.textContent, "");
      assert.equal(select(root, ADMIN_ID).disabled, true);
      assert.equal(select(root, ADMIN_ID).value, "admin");
      assert.match(root.querySelector(".admin-notice").textContent, /alice is the only admin/);
    });

    it("follows the stream and shows the connection on the live line", async () => {
      const { socket, leave } = await live({ line: true });
      assert.deepEqual(socket.streams, ["users"]);
      const line = document.getElementById("live-line");
      socket.setState("lost");
      assert.equal(line.textContent, "Live updates unavailable");
      assert.equal(line.title, LOST_REASON);
      socket.setState("open");
      assert.equal(line.title, LIVE_HINT);
      leave();
      socket.setState("lost");
      assert.equal(line.textContent, "Live");
      // Without the line
      const other = await live();
      other.socket.setState("lost");
    });

    it("shows the last change of the user accounts on the live line", async () => {
      const { socket } = await live({ line: true });
      const line = document.getElementById("live-line");
      const at = "2026-12-15T15:04:00+00:00";
      await socket.update("users", stream(changed(VIEWER_ID, {}), at, "bob"));
      assert.equal(line.textContent, `Live · last change ${formatDateTime(at)} by bob`);
      // An older change does not replace it, e.g. a stale update
      await socket.update("users", stream(changed(VIEWER_ID, {}), "2026-12-15T14:00:00+00:00", "carol"));
      assert.equal(line.textContent, `Live · last change ${formatDateTime(at)} by bob`);
      socket.setState("lost");
      socket.setState("open");
      assert.equal(line.textContent, `Live · last change ${formatDateTime(at)} by bob`);
    });

    it("updates the rows in place: changed, new and deleted users, and the staged roles", async () => {
      const ZOE_ID = "9d1e2f3a-4b5c-4d6e-8f7a-8b9c0d1e2f39";
      const { root, state, socket } = await live();
      choose(root, VIEWER_ID, "editor");
      choose(root, OLD_ID, "admin");
      const users = changed(VIEWER_ID, { role: "editor", email: "s1@example.com" }).filter(
        (user) => user.id !== EDITOR_ID,
      );
      users.push({
        ...users[0],
        id: ZOE_ID,
        username: "zoe",
        role: "viewer",
        email: "",
      });
      await socket.update("users", stream(users));
      assert.equal(row(root, EDITOR_ID), null);
      assert.equal(row(root, VIEWER_ID).querySelector(".admin-email").textContent, "s1@example.com");
      assert.ok(row(root, ZOE_ID));
      assert.equal(state.tabs.el.querySelector(".count").textContent, "4");
      // The staged role that equals the new one is dropped, the other one is kept
      assert.deepEqual([...state.staged], [[OLD_ID, "admin"]]);
      assert.equal(state.unsaved.textContent, "1 unsaved change");
    });

    it("closes the forms of a user deleted meanwhile", async () => {
      const { root, state, socket } = await live();
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      await socket.update("users", stream(data().users.filter((user) => user.id !== VIEWER_ID)));
      assert.equal(root.querySelector(".admin-edit"), null);
      assert.equal(state.status.textContent, "carol was deleted meanwhile");
      state.openPassword(state.users.find((user) => user.id === EDITOR_ID));
      state.errors.set(OLD_ID, "Refused");
      await socket.update(
        "users",
        stream(data().users.filter((user) => ![VIEWER_ID, EDITOR_ID, OLD_ID].includes(user.id))),
      );
      assert.equal(root.querySelector(".admin-password"), null);
      assert.equal(state.status.textContent, "bob was deleted meanwhile");
      assert.equal(state.errors.size, 0);
    });

    it("takes the changes into an untouched edit form, keeping the focus", async () => {
      const { root, state, socket } = await live();
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [username, name, email] = editInputs(root, VIEWER_ID);
      name.focus();
      name.setSelectionRange(2, 4);
      await socket.update("users", stream(changed(VIEWER_ID, { email: "s1@example.com" })));
      assert.deepEqual([...editInputs(root, VIEWER_ID)], [username, name, email], "the same form");
      assert.equal(document.activeElement, name);
      assert.deepEqual([name.selectionStart, name.selectionEnd], [2, 4]);
      await socket.update("users", stream(changed(VIEWER_ID, { last_name: "Two", email: "s1@example.com" })));
      assert.equal(name.value, "Carol Two");
      assert.equal(email.value, "s1@example.com");
      assert.ok(name.closest(".field").classList.contains("admin-updated"));
      assert.equal(name.closest(".field").querySelectorAll(".admin-updated-tag").length, 1);
      assert.equal(document.activeElement, name);
      assert.equal(state.banner.hidden, true);
      // Again, and a change of the role only
      await socket.update("users", stream(changed(VIEWER_ID, { last_name: "Three", email: "s1@example.com" })));
      assert.equal(name.closest(".field").querySelectorAll(".admin-updated-tag").length, 1);
      // The tag follows the text of the label
      assert.equal(name.closest(".field").firstChild.nextSibling.textContent, "updated");
      email.focus();
      await socket.update(
        "users",
        stream(changed(VIEWER_ID, { last_name: "Three", email: "s1@example.com", role: "editor" })),
      );
      assert.equal(document.activeElement, email, "an email input has no selection to restore");
    });

    it("shows conflicts in the edit form, which block saving until resolved", async () => {
      const { root, state, socket, fetchFn } = await live();
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [username, name, email] = editInputs(root, VIEWER_ID);
      type(name, "Caro Clark");
      type(email, "stu@example.com");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Carolin", email: "x@example.com" })));
      // The detail row is built again with every change: the form and the boxes move into the new one
      const form = {
        querySelector: (q) => detail(root, VIEWER_ID).querySelector(q),
        querySelectorAll: (q) => detail(root, VIEWER_ID).querySelectorAll(q),
      };
      const boxes = form.querySelectorAll(".admin-theirs");
      assert.deepEqual(
        [...boxes].map((box) => box.querySelector(".admin-theirs__who").textContent),
        ["Someone else set the full name", "Someone else set the email"],
      );
      assert.equal(boxes[0].querySelector(".admin-theirs__value").textContent, "Carolin Clark");
      assert.equal(boxes[1].querySelector(".admin-theirs__value").textContent, "x@example.com");
      assert.ok(name.closest(".field").classList.contains("admin-conflict"));
      assert.equal(form.querySelector("button[type=submit]").disabled, true);
      assert.equal(state.banner.hidden, false);
      assert.match(state.banner.textContent, /carol was changed at 13:05:00 while you were editing\./);
      assert.match(state.banner.textContent, /2 fields you changed were also changed by someone else/);
      const calls = fetchFn.calls.length;
      assert.equal(await state.saveDetails(state.users[3], {}), "Resolve 2 conflicts to save");
      assert.equal(fetchFn.calls.length, calls);
      state.banner.querySelector(".admin-review").click();
      assert.equal(document.activeElement, name);
      // The same change again: the conflicts stay
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Carolin", email: "x@example.com" })));
      assert.equal(form.querySelectorAll(".admin-theirs").length, 2);
      // Changed again: the box shows the newer value
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Caroli", email: "x@example.com" })));
      assert.equal(form.querySelectorAll(".admin-theirs").length, 2);
      assert.equal(form.querySelector(".admin-theirs__value").textContent, "Caroli Clark");
      form.querySelector(".admin-use-theirs").click();
      assert.equal(name.value, "Caroli Clark");
      assert.equal(state.banner.hidden, false);
      form.querySelector(".admin-keep-mine").click();
      assert.equal(email.value, "stu@example.com");
      assert.equal(form.querySelector("button[type=submit]").disabled, false);
      assert.equal(state.banner.hidden, true);
    });

    it("merges the username like the other fields of the edit form", async () => {
      const { root, state, socket } = await live();
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [username, name] = editInputs(root, VIEWER_ID);
      // Untouched: takes the new username
      await socket.update("users", stream(changed(VIEWER_ID, { username: "stud" })));
      assert.equal(username.value, "stud");
      assert.ok(username.closest(".field").classList.contains("admin-updated"));
      assert.equal(row(root, VIEWER_ID).querySelector(".table__title").textContent, "stud");
      // Both changed it: a conflict, which blocks saving
      type(username, "mine");
      type(name, "Caro Clark");
      await socket.update("users", stream(changed(VIEWER_ID, { username: "theirs" })));
      const box = detail(root, VIEWER_ID).querySelector(".admin-theirs");
      assert.equal(box.querySelector(".admin-theirs__who").textContent, "Someone else set the username");
      assert.equal(box.querySelector(".admin-theirs__value").textContent, "theirs");
      assert.ok(username.closest(".field").classList.contains("admin-conflict"));
      assert.equal(detail(root, VIEWER_ID).querySelector("button[type=submit]").disabled, true);
      assert.match(state.banner.textContent, /theirs was changed at 13:05:00 while you were editing\./);
      box.querySelector(".admin-use-theirs").click();
      assert.equal(username.value, "theirs");
      assert.equal(name.value, "Caro Clark", "the other edits are kept");
      assert.equal(detail(root, VIEWER_ID).querySelector("button[type=submit]").disabled, false);
      // Discard shows the new username again
      type(username, "again");
      state.banner.hidden = false;
      state.banner.querySelector(".admin-discard").click();
      assert.equal(username.value, "theirs");
    });

    it("resolves a conflict both changed alike, and discards or dismisses", async () => {
      const { root, state, socket } = await live();
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [username, name, email] = editInputs(root, VIEWER_ID);
      type(name, "Caro Clark");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Carolin" })));
      assert.equal(state.edit.conflicts.size, 1);
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Caro" })));
      assert.equal(state.edit.conflicts.size, 0);
      assert.match(state.banner.textContent, /Your changes are kept/);
      // Only mine changed, theirs elsewhere: kept, with the banner
      type(email, "stu@example.com");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Caro", last_name: "Two" })));
      assert.equal(name.value, "Caro Two");
      assert.match(state.banner.textContent, /Your changes are kept/);
      state.banner.querySelector(".admin-dismiss").click();
      assert.equal(state.banner.hidden, true);
      type(name, "Mine");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Theirs", last_name: "" })));
      state.banner.querySelector(".admin-discard").click();
      assert.equal(name.value, "Theirs");
      assert.equal(email.value, "");
      assert.equal(state.edit.conflicts.size, 0);
      assert.equal(state.banner.hidden, true);
      // Closing the form hides the banner
      type(name, "Again");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Other", last_name: "" })));
      state.openEdit(null);
      assert.equal(state.banner.hidden, true);
    });

    it("applies the changes that arrive during a request of the page once it is done", async () => {
      let release;
      const fetchFn = api({
        [`PATCH ${USERS_URL}${VIEWER_ID}/`]: (body) =>
          new Promise((resolve) => {
            release = () => resolve(jsonResponse({ ...data().users[3], ...body }));
          }),
        [`POST ${USERS_URL}`]: () => jsonResponse({ error: "Server error" }, 500),
      });
      const { root, state, socket } = await live({ fetchFn });
      const student = state.users.find((user) => user.id === VIEWER_ID);
      state.openEdit(student);
      const saving = state.saveDetails(student, { first_name: "Caro", last_name: "Clark", email: "" });
      // The own change, and a later one of someone else
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Caro", email: "" })));
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Caro", email: "", role: "editor" })));
      assert.equal(state.pending[3].role, "editor");
      release();
      assert.equal(await saving, null);
      assert.equal(state.pending, null);
      assert.equal(state.users[3].role, "editor");
      assert.equal(state.status.textContent, "carol saved");
      assert.equal(root.querySelector(".admin-edit"), null);
      // A failed request applies them too
      let failing;
      const create = state.create({ username: "x" });
      failing = changed(VIEWER_ID, { first_name: "Late" });
      await socket.update("users", stream(failing));
      await create;
      assert.equal(state.users[3].first_name, "Late");
      // The focus on a role select is kept by its id, a link button loses it
      select(root, EDITOR_ID).focus();
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Later" })));
      assert.equal(document.activeElement, select(root, EDITOR_ID));
      row(root, EDITOR_ID).querySelector(".admin-action--edit").focus();
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "Latest" })));
      assert.notEqual(document.activeElement?.closest?.("tr"), row(root, EDITOR_ID));
    });

    describe("two admins changing the same role", () => {
      const carol = () => data().users.find((user) => user.id === VIEWER_ID);
      const changedResponse = (changes) =>
        jsonResponse({ error: "The user was changed by someone else.", details: { ...carol(), ...changes } }, 412);
      /** The answers to the PATCH requests of carol, one after the other. */
      const answers = (...responses) => api({ [`PATCH ${USERS_URL}${VIEWER_ID}/`]: () => responses.shift() });
      const patches = (fetchFn) => fetchFn.calls.filter((call) => call.method === "PATCH");

      it("saves the role again based on the new version if the role was not changed", async () => {
        const saved = { ...carol(), first_name: "Caz", role: "editor", revision: "rev-3" };
        const fetchFn = answers(changedResponse({ first_name: "Caz", revision: "rev-2" }), jsonResponse(saved));
        const { root, state } = await live({ fetchFn });
        choose(root, VIEWER_ID, "editor");
        assert.equal(await state.save(), 1);
        assert.deepEqual(
          patches(fetchFn).map((call) => [call.body, call.ifMatch]),
          [
            [{ role: "editor" }, '"rev-carol-1"'],
            [{ role: "editor" }, '"rev-2"'],
          ],
        );
        assert.equal(state.status.textContent, "1 role saved");
        assert.equal(state.banner.hidden, true);
        assert.equal(row(root, VIEWER_ID).querySelector(".table__sub").textContent, "Caz Clark");
      });

      it("shows the banner if the role was changed too, and saves mine on the next save", async () => {
        const answer = answers(
          changedResponse({ role: "admin", revision: "rev-2" }),
          jsonResponse({ ...carol(), role: "editor", revision: "rev-3" }),
        );
        const { root, state, socket } = await live({
          fetchFn: async (url, init) => {
            // dave was changed to the role staged here: nothing is left to save
            if (url === `${USERS_URL}${OLD_ID}/` && init.method === "PATCH") {
              return jsonResponse({ error: "Changed.", details: { ...data().users[1], role: "editor" } }, 412);
            }
            return answer(url, init);
          },
        });
        choose(root, VIEWER_ID, "editor");
        choose(root, OLD_ID, "editor");
        assert.equal(await state.save(), 0);
        assert.equal(state.status.textContent, "");
        assert.equal(state.banner.hidden, false);
        assert.match(state.banner.textContent, /carol was changed at 13:05:00 while you were editing\./);
        assert.match(state.banner.textContent, /1 field you changed was also changed by someone else/);
        assert.equal(state.banner.querySelector(".admin-dismiss").hidden, true);
        // Mine stays staged, on top of theirs
        assert.equal(state.unsaved.textContent, "1 unsaved change");
        assert.equal(select(root, VIEWER_ID).value, "editor");
        assert.equal(select(root, VIEWER_ID).title, "Changed from Admin, not saved yet");
        assert.equal(select(root, OLD_ID).value, "editor");
        assert.doesNotMatch(select(root, OLD_ID).className, /changed/);
        // "Review conflicts" goes to the role
        state.banner.querySelector(".admin-review").click();
        assert.equal(document.activeElement, select(root, VIEWER_ID));
        // Opening and closing the edit form of another user keeps the banner
        state.openEdit(state.users.find((user) => user.id === EDITOR_ID));
        state.openEdit(null);
        assert.equal(state.banner.hidden, false);
        // Another change of the stream keeps it, too
        await socket.update("users", stream(state.users.map((user) => ({ ...user, last_name: "x" }))));
        assert.equal(state.banner.hidden, false);
        // Saving again sends mine based on their version
        assert.equal(await state.save(), 1);
        assert.equal(patches(answer).at(-1).ifMatch, '"rev-2"');
        assert.equal(state.banner.hidden, true);
        assert.equal(state.unsaved.textContent, "");
      });

      it("drops mine with discard, and resolves by picking a role again", async () => {
        const fetchFn = answers(
          changedResponse({ role: "admin", revision: "rev-2" }),
          changedResponse({ role: "viewer", revision: "rev-3" }),
          jsonResponse({ error: "Precondition failed." }, 412),
        );
        const { root, state } = await live({ fetchFn });
        choose(root, VIEWER_ID, "editor");
        await state.save();
        state.banner.querySelector(".admin-discard").click();
        assert.equal(state.banner.hidden, true);
        assert.equal(state.unsaved.textContent, "");
        assert.equal(select(root, VIEWER_ID).value, "admin");
        // Picking a role again resolves the conflict
        choose(root, VIEWER_ID, "editor");
        assert.equal(patches(fetchFn).length, 1);
        await state.save();
        assert.equal(patches(fetchFn).at(-1).ifMatch, '"rev-2"');
        assert.equal(state.banner.hidden, false);
        // Picking theirs unstages it
        choose(root, VIEWER_ID, "viewer");
        assert.equal(state.banner.hidden, true);
        assert.equal(state.unsaved.textContent, "");
        // A 412 without the user is shown on the row
        choose(root, VIEWER_ID, "editor");
        assert.equal(await state.save(), 0);
        assert.equal(detail(root, VIEWER_ID).textContent, "Precondition failed.");
        assert.equal(state.banner.hidden, true);
      });
    });

    it("keeps an open password form and tells an emptied value, with the time of the browser", async () => {
      const root = page();
      const socket = new FakeLiveSocket();
      const state = await mount(root, deps(api(), { socket, document }));
      const student = state.users.find((user) => user.id === VIEWER_ID);
      // Saving without an open form has no conflicts
      assert.equal(await state.saveDetails(student, { email: "" }), null);
      state.openPassword(student);
      const input = detail(root, VIEWER_ID).querySelector(".admin-password input");
      input.value = "typed";
      await socket.update("users", stream(changed(VIEWER_ID, { last_name: "Two" })));
      assert.equal(detail(root, VIEWER_ID).querySelector(".admin-password input"), input);
      assert.equal(input.value, "typed");
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [, name] = editInputs(root, VIEWER_ID);
      type(name, "Mine");
      await socket.update("users", stream(changed(VIEWER_ID, { first_name: "", last_name: "" })));
      assert.equal(detail(root, VIEWER_ID).querySelector(".admin-theirs__value").textContent, "empty");
      assert.match(state.banner.textContent, /was changed at \d\d:\d\d:\d\d while/);
    });
  });
});
