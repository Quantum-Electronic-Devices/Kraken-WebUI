import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { MERGED_TEXT } from "../admin/user_requests.js";
import { mount } from "../pages/admin_users.js";
import { EDITOR_ID, USERS_URL, VIEWER_ID, data } from "./admin_fixtures.js";
import { jsonResponse, type } from "./helpers.js";
import { api, changed, deps, detail, editInputs, live, page, row, stream } from "./admin_users_helpers.js";

const CHANGED = "The user was changed by someone else.";
/** The fixture user with `id`, with `changes`. */
const userOf = (id, changes = {}) => ({ ...data().users.find((user) => user.id === id), ...changes });
/** The refusal of a change of the user `id` based on an older revision, with the current user. */
const stale = (id, changes) => jsonResponse({ error: CHANGED, details: userOf(id, changes) }, 412);
/** A fake API answering the requests `method` of the user `id` one after the other. */
const answers = (method, id, ...responses) => api({ [`${method} ${USERS_URL}${id}/`]: () => responses.shift() });
const calls = (fetchFn, method) =>
  fetchFn.calls.filter((call) => call.method === method).map((call) => [call.body, call.ifMatch]);

describe("admin users page: changes based on a version of the user", () => {
  describe("edit form", () => {
    it("merges a 412 into the form: a conflict blocks saving, the next save uses the new version", async () => {
      const saved = userOf(VIEWER_ID, { email: "carol@example.com", revision: "rev-3" });
      const fetchFn = answers(
        "PATCH",
        VIEWER_ID,
        stale(VIEWER_ID, { email: "erin@example.com", revision: "rev-2" }),
        jsonResponse(saved),
      );
      const { root, state } = await live({ fetchFn });
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      const [, , email] = editInputs(root, VIEWER_ID);
      type(email, "carol@example.com");
      assert.equal(await state.edit.form.submit(), "Resolve 1 conflict to save");
      const form = detail(root, VIEWER_ID).querySelector("form.admin-edit");
      assert.equal(form.querySelector(".admin-edit__error").textContent, "Resolve 1 conflict to save");
      const box = detail(root, VIEWER_ID).querySelector(".admin-theirs");
      assert.equal(box.querySelector(".admin-theirs__who").textContent, "Someone else set the email");
      assert.equal(box.querySelector(".admin-theirs__value").textContent, "erin@example.com");
      assert.equal(form.querySelector("button[type=submit]").disabled, true);
      assert.match(state.banner.textContent, /carol was changed at 13:05:00 while you were editing\./);
      assert.equal(row(root, VIEWER_ID).querySelector(".admin-email").textContent, "erin@example.com");
      // Keep mine and save again: based on their version
      box.querySelector(".admin-keep-mine").click();
      assert.equal(await state.edit.form.submit(), null);
      assert.deepEqual(calls(fetchFn, "PATCH"), [
        [{ email: "carol@example.com" }, '"rev-carol-1"'],
        [{ email: "carol@example.com" }, '"rev-2"'],
      ]);
      assert.equal(detail(root, VIEWER_ID), null);
      assert.equal(state.status.textContent, "carol saved");
      assert.equal(row(root, VIEWER_ID).querySelector(".admin-email").textContent, "carol@example.com");
    });

    it("takes the changes of a 412 that do not conflict; the admin saves again based on them", async () => {
      const fetchFn = answers(
        "PATCH",
        VIEWER_ID,
        stale(VIEWER_ID, { last_name: "Cole", role: "editor", revision: "rev-6" }),
        jsonResponse(userOf(VIEWER_ID, { last_name: "Cole", role: "editor", email: "c@example.com" })),
      );
      const { root, state, socket } = await live({ fetchFn });
      state.openEdit(state.users.find((user) => user.id === VIEWER_ID));
      // A change of the stream that leaves the fields of the form alone: the edits are based on it
      await socket.update("users", stream(changed(VIEWER_ID, { is_active: false, revision: "rev-5" })));
      const [, name, email] = editInputs(root, VIEWER_ID);
      type(email, "c@example.com");
      // The form shows the merged values and waits for the admin
      assert.equal(await state.edit.form.submit(), MERGED_TEXT);
      assert.deepEqual(calls(fetchFn, "PATCH"), [[{ email: "c@example.com" }, '"rev-5"']]);
      assert.equal(name.value, "Carol Cole");
      assert.equal(email.value, "c@example.com");
      assert.equal(await state.edit.form.submit(), null);
      assert.deepEqual(calls(fetchFn, "PATCH"), [
        [{ email: "c@example.com" }, '"rev-5"'],
        [{ email: "c@example.com" }, '"rev-6"'],
      ]);
      assert.equal(name.value, "Carol Cole");
      assert.equal(state.status.textContent, "carol saved");
      assert.equal(row(root, VIEWER_ID).querySelector(".table__sub").textContent, "Carol Cole");
    });

    it("shows a 412 as an error if the form was closed or is not open", async () => {
      let release;
      const fetchFn = api({
        [`PATCH ${USERS_URL}${VIEWER_ID}/`]: () =>
          new Promise((resolve) => {
            release = () => resolve(stale(VIEWER_ID, { email: "erin@example.com", revision: "rev-2" }));
          }),
      });
      const { root, state } = await live({ fetchFn });
      const carol = state.users.find((user) => user.id === VIEWER_ID);
      state.openEdit(carol);
      const saving = state.requests.saveDetails(carol, { email: "x@example.com" });
      state.openEdit(null);
      release();
      assert.deepEqual(await saving, CHANGED);
      assert.equal(root.querySelector(".admin-edit"), null);
      // Without an open form there is no revision to send
      const again = state.requests.saveDetails(carol, { email: "x@example.com" });
      release();
      assert.deepEqual(await again, CHANGED);
      assert.deepEqual(
        calls(fetchFn, "PATCH").map(([, ifMatch]) => ifMatch),
        ['"rev-carol-1"', undefined],
      );
    });
  });

  describe("activate and deactivate", () => {
    it("sends the revision of the row and treats a 412 with the wanted state as done", async () => {
      const root = page();
      const fetchFn = answers("PATCH", EDITOR_ID, stale(EDITOR_ID, { is_active: false, revision: "rev-bob-2" }));
      const state = await mount(root, deps(fetchFn));
      await state.requests.setActive(state.users[0], false);
      assert.deepEqual(calls(fetchFn, "PATCH"), [[{ is_active: false }, '"rev-bob-1"']]);
      assert.equal(state.status.textContent, "bob deactivated");
      assert.equal(detail(root, EDITOR_ID), null);
      assert.equal(row(root, EDITOR_ID).className, "is-disabled");
      assert.equal(state.users[0].revision, "rev-bob-2");
    });

    it("shows the current user with the refusal on the row, without trying again", async () => {
      const root = page();
      const fetchFn = answers("PATCH", EDITOR_ID, stale(EDITOR_ID, { first_name: "Dave", revision: "rev-bob-2" }));
      const state = await mount(root, deps(fetchFn));
      await state.requests.setActive(state.users[0], false);
      assert.equal(calls(fetchFn, "PATCH").length, 1);
      assert.equal(detail(root, EDITOR_ID).textContent, CHANGED);
      assert.equal(row(root, EDITOR_ID).className, "");
      assert.equal(row(root, EDITOR_ID).querySelector(".table__sub").textContent, "Dave Baker");
      assert.equal(state.status.textContent, "");
    });

    it("changes a user without a known revision regardless", async () => {
      const users = data().users.map(({ revision, ...user }) => user);
      const fetchFn = api({ [`GET ${USERS_URL}`]: jsonResponse(users) });
      const state = await mount(page(), deps(fetchFn));
      await state.requests.setActive(state.users[0], false);
      assert.deepEqual(calls(fetchFn, "PATCH"), [[{ is_active: false }, undefined]]);
    });
  });

  describe("delete", () => {
    it("sends the revision of the row and shows a 412 with the current user on the row", async () => {
      const root = page();
      const fetchFn = answers(
        "DELETE",
        EDITOR_ID,
        stale(EDITOR_ID, { username: "erin", revision: "rev-bob-2" }),
        jsonResponse(undefined, 204),
      );
      const state = await mount(root, deps(fetchFn));
      assert.equal(await state.requests.remove(state.users[0]), false);
      assert.equal(detail(root, EDITOR_ID).textContent, CHANGED);
      assert.equal(row(root, EDITOR_ID).querySelector(".table__title").textContent, "erin");
      // The admin decides again, on the current user
      assert.equal(await state.requests.remove(state.users.find((user) => user.id === EDITOR_ID)), true);
      assert.deepEqual(calls(fetchFn, "DELETE"), [
        [undefined, '"rev-bob-1"'],
        [undefined, '"rev-bob-2"'],
      ]);
      assert.equal(state.status.textContent, "erin deleted");
    });
  });
});
