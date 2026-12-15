import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { autoMount, mount } from "../pages/admin_users.js";
import { ADMIN_ID, EDITOR_ID, USERS_URL, data } from "./admin_fixtures.js";
import { jsonResponse, tick } from "./helpers.js";

const STUDENT_ID = 3;
const OLD_ID = 4;

/** The server-rendered mount element. */
function page() {
  document.body.replaceChildren();
  const root = document.createElement("div");
  root.id = "admin-users";
  Object.assign(root.dataset, {
    usersUrl: USERS_URL,
    settingsPageUrl: "/admin/settings/",
    usersPageUrl: "/admin/users/",
    userCount: "4",
    currentUserId: String(ADMIN_ID),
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
    calls.push({ method, url, body });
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

function fakeLocation() {
  const location = { pathname: "/admin/users/", search: "", assigned: [] };
  location.assign = (url) => location.assigned.push(url);
  return location;
}

const deps = (fetchFn, extra = {}) => ({
  fetchFn,
  location: fakeLocation(),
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
const click = (el) => el.dispatchEvent(new Event("click", { bubbles: true }));
const conflict = (message) => jsonResponse({ error: message }, 409);

describe("admin users page", () => {
  it("renders the role cards, the users and the single-admin notice", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    assert.equal(root.querySelectorAll(".admin-role").length, 3);
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .table__title")].map((el) => el.textContent),
      ["mlab", "olduser", "pbaus", "student1"],
    );
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .admin-email")].map((el) => el.textContent),
      ["lab@example.com", "–", "p.baus@example.com", "–"],
    );
    assert.equal(
      [...root.querySelectorAll("thead th")].map((el) => el.textContent).join("|"),
      "User|Email|Role|Active|Last sign-in|Actions",
    );
    assert.equal(row(root, ADMIN_ID).querySelector(".admin-you").textContent, "you");
    assert.equal(select(root, ADMIN_ID).disabled, true);
    assert.equal(row(root, OLD_ID).className, "is-disabled");
    assert.match(root.querySelector(".admin-notice").textContent, /pbaus is the only admin/);
    assert.equal(root.querySelector(".tabs__tab[aria-current=page]").textContent, "Users and roles 4");
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.unsaved.textContent, "");
    assert.equal(state.hasChanges(), false);
  });

  it("stages role changes and saves them per user", async () => {
    const root = page();
    const fetchFn = api({ [`PATCH ${USERS_URL}${EDITOR_ID}/`]: conflict("Cannot demote 'mlab'.") });
    const state = await mount(root, deps(fetchFn));
    choose(root, STUDENT_ID, "editor");
    assert.match(select(root, STUDENT_ID).className, /admin-select--changed/);
    assert.equal(select(root, STUDENT_ID).title, "Changed from Viewer, not saved yet");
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
        [`${USERS_URL}${STUDENT_ID}/`, { role: "editor" }],
        [`${USERS_URL}${EDITOR_ID}/`, { role: "viewer" }],
      ],
    );
    assert.equal(state.status.textContent, "1 role saved");
    assert.equal(state.unsaved.textContent, "1 unsaved change");
    assert.equal(select(root, STUDENT_ID).value, "editor");
    assert.doesNotMatch(select(root, STUDENT_ID).className, /changed/);
    assert.match(select(root, EDITOR_ID).className, /changed/);
    assert.equal(detail(root, EDITOR_ID).textContent, "Cannot demote 'mlab'.");
    // Changing the role again clears the error of the row
    choose(root, EDITOR_ID, "editor");
    assert.equal(detail(root, EDITOR_ID), null);
    assert.equal(await state.save(), 0);
    assert.equal(state.status.textContent, "");
  });

  it("keeps staged roles while acting immediately on other users", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    choose(root, STUDENT_ID, "admin");
    click(row(root, EDITOR_ID).querySelector(".admin-action--active"));
    await tick();
    assert.equal(row(root, EDITOR_ID).className, "is-disabled");
    assert.equal(row(root, EDITOR_ID).querySelector(".admin-action--active").textContent, "Reactivate");
    assert.equal(state.status.textContent, "mlab deactivated");
    assert.equal(select(root, STUDENT_ID).value, "admin");
    await state.setActive(
      data().users.find((user) => user.id === OLD_ID),
      true,
    );
    assert.equal(row(root, OLD_ID).className, "");
    assert.equal(state.status.textContent, "olduser reactivated");
  });

  it("shows refusals of immediate actions on the row", async () => {
    const root = page();
    const location = fakeLocation();
    const fetchFn = api({
      [`PATCH ${USERS_URL}${EDITOR_ID}/`]: conflict("Refused."),
      [`DELETE ${USERS_URL}${EDITOR_ID}/`]: conflict("Cannot delete."),
      [`PATCH ${USERS_URL}${STUDENT_ID}/`]: jsonResponse({ error: "Authentication required." }, 401),
      [`DELETE ${USERS_URL}${STUDENT_ID}/`]: jsonResponse({ error: "Authentication required." }, 401),
    });
    const state = await mount(root, deps(fetchFn, { location }));
    const [editor, , , student] = state.users;
    await state.setActive(editor, false);
    assert.equal(detail(root, EDITOR_ID).textContent, "Refused.");
    assert.equal(await state.remove(editor), false);
    assert.equal(detail(root, EDITOR_ID).textContent, "Cannot delete.");
    await state.setActive(student, false);
    assert.equal(await state.remove(student), false);
    assert.equal(detail(root, STUDENT_ID), null);
    choose(root, STUDENT_ID, "editor");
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
    choose(root, STUDENT_ID, "editor");
    click(row(root, STUDENT_ID).querySelector(".admin-action--delete"));
    assert.deepEqual(questions, ["Delete the user student1? This cannot be undone."]);
    assert.equal(fetchFn.calls.length, 1);
    answer = true;
    assert.equal(await state.remove(state.users[3]), true);
    assert.equal(row(root, STUDENT_ID), null);
    assert.equal(state.status.textContent, "student1 deleted");
    assert.equal(state.unsaved.textContent, "");
    assert.equal(root.querySelector(".tabs__tab[aria-current=page] .count").textContent, "3");
  });

  it("sets passwords inline", async () => {
    const root = page();
    const location = fakeLocation();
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
    assert.equal(state.status.textContent, "Password of mlab changed");
    assert.deepEqual(fetchFn.calls.at(-1).body, { password: "a-long-new-password" });
    // The own password and cancelling
    click(row(root, ADMIN_ID).querySelector(".admin-action--password"));
    assert.ok(detail(root, ADMIN_ID).querySelector("form"));
    click(detail(root, ADMIN_ID).querySelector("button[type=button]"));
    assert.equal(detail(root, ADMIN_ID), null);
  });

  it("edits the name and email address inline", async () => {
    const root = page();
    const location = fakeLocation();
    const taken = data().email_422;
    let next = jsonResponse(taken.body, taken.status);
    const fetchFn = api({ [`PATCH ${USERS_URL}${STUDENT_ID}/`]: () => next });
    const state = await mount(root, deps(fetchFn, { location }));
    // The edit and the password form of a user replace each other
    click(row(root, STUDENT_ID).querySelector(".admin-action--password"));
    click(row(root, STUDENT_ID).querySelector(".admin-action--edit"));
    assert.equal(root.querySelector(".admin-password:not(.admin-edit)"), null);
    const form = detail(root, STUDENT_ID).querySelector("form.admin-edit");
    const [name, email] = form.querySelectorAll("input");
    assert.equal(document.activeElement, name);
    assert.equal(name.value, "Student One");
    email.value = "LAB@example.com";
    form.dispatchEvent(new Event("submit", { cancelable: true }));
    await tick();
    await tick();
    assert.equal(
      form.querySelector('[data-error-of="email"]').textContent,
      "The email address is already used by 'mlab'.",
    );
    assert.equal(email.getAttribute("aria-invalid"), "true");
    assert.deepEqual(fetchFn.calls.at(-1).body, { first_name: "Student", last_name: "One", email: "LAB@example.com" });
    const student = state.users[3];
    next = jsonResponse({ error: "The user is invalid." }, 422);
    assert.equal(await state.saveDetails(student, {}), "The user is invalid.");
    next = jsonResponse({ error: "Server error" }, 500);
    assert.equal(await state.saveDetails(student, {}), "Server error");
    next = jsonResponse({ error: "Authentication required." }, 401);
    assert.deepEqual(await state.saveDetails(student, {}), {});
    assert.equal(location.assigned.length, 1);
    next = jsonResponse({ ...student, email: "student1@example.com" });
    assert.equal(await state.saveDetails(student, { email: "student1@example.com" }), null);
    assert.equal(detail(root, STUDENT_ID), null);
    assert.equal(row(root, STUDENT_ID).querySelector(".admin-email").textContent, "student1@example.com");
    assert.equal(state.status.textContent, "student1 saved");
    // Opening the password form closes the edit form, cancelling closes it
    state.openEdit(student);
    state.openPassword(student);
    assert.equal(root.querySelector(".admin-edit"), null);
    state.openEdit(student);
    click(detail(root, STUDENT_ID).querySelector("button[type=button]"));
    assert.equal(detail(root, STUDENT_ID), null);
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
    const location = fakeLocation();
    const state = await mount(root, deps(fetchFn, { location }));
    const user = { username: "newbie", first_name: "New", last_name: "Bie", role: "editor", password: "pw" };
    assert.deepEqual(await state.create(user), invalid.body.details);
    assert.deepEqual(await state.create(user), { username: ["A user named 'mlab' already exists."] });
    assert.equal(await state.create(user), "Invalid.");
    assert.equal(await state.create(user), "Server error");
    assert.deepEqual(await state.create(user), {});
    assert.equal(location.assigned.length, 1);
    assert.equal(await state.create(user), null);
    assert.deepEqual(fetchFn.calls.at(-1).body, user);
    assert.deepEqual(
      [...root.querySelectorAll("tbody tr .table__title")].map((el) => el.textContent),
      ["mlab", "newbie", "olduser", "pbaus", "student1"],
    );
    assert.equal(root.querySelector(".tabs__tab[aria-current=page] .count").textContent, "5");
    assert.ok(state.panel.el.isConnected);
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
    const location = fakeLocation();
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
});
