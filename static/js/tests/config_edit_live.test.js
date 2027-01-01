import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { DELETED_USER, OUTSIDE } from "../config/live_changes.js";
import { mount } from "../pages/config_edit.js";
import { clockTime } from "../lib/conflicts.js";
import { NO_CHANGES, bannerSummary, displayValue } from "../lib/merge.js";
import { HOST_ID, data, schema } from "./config_fixtures.js";
import { FakeLiveSocket, changeStream, click, fakeFetch, fakeLocation, jsonResponse, tick, type } from "./helpers.js";

const URL = `/api/config/hosts/${HOST_ID}/`;
const TIME = "2026-12-04T14:32:07Z";
const AT = clockTime(TIME);
const NOW = new Date(2026, 11, 4, 15, 0, 1).getTime();

const host = (extra = {}) => ({ ...data().documents.hosts.documents[0], _revision: "r1", ...extra });

function page() {
  document.body.replaceChildren();
  const crumb = document.createElement("span");
  crumb.className = "breadcrumbs__item--current";
  const root = document.createElement("div");
  Object.assign(root.dataset, {
    slug: "hosts",
    docId: HOST_ID,
    schemaUrl: "/api/config/schema/",
    collectionUrl: "/api/config/hosts/",
    listUrl: "/config/hosts/",
    configUrl: "/config/",
    graphUrl: "/api/topology/graph/",
    canEdit: "true",
  });
  document.body.append(crumb, root);
  return root;
}

/** Mount the editor of the DMM host. `doc` answers GET of the document, `put` (function) answers the writes. */
async function editor({
  doc = () => jsonResponse(host()),
  put = null,
  stream = true,
  newDoc = false,
  now = () => NOW,
  window = undefined,
} = {}) {
  const fixture = data();
  const root = page();
  if (newDoc) {
    root.dataset.docId = "";
  }
  const fetchFn = fakeFetch({
    "/api/config/schema/": schema(),
    "/api/topology/graph/": fixture.graph,
    [URL]: (url, init) => (init.method ? put(url, init) : doc(url, init)),
    "/api/config/hosts/": fixture.documents.hosts,
  });
  const location = fakeLocation();
  const socket = new FakeLiveSocket();
  const state = await mount(root, {
    fetchFn,
    document,
    socket: stream ? socket : null,
    ...(now ? { now } : {}),
    location,
    confirmDelete: async () => [],
    window,
  });
  return { root, state, fetchFn, source: changeStream(socket), location };
}

const input = (root, name) => root.querySelector(`[name=${name}]`);
const change = (document, extra = {}) => ({
  op: "update",
  slug: "hosts",
  id: HOST_ID,
  document,
  revision: document._revision,
  user: "alice",
  time: TIME,
  ...extra,
});
const tags = (root) =>
  [...root.querySelectorAll(".config-updated-tag")].map((tag) => tag.closest(".field").querySelector("[name]").name);

afterEach(() => {
  document.body.replaceChildren();
});

describe("config editor: live updates", () => {
  it("subscribes for existing documents only", async () => {
    assert.ok((await editor()).source.subscribed);
    assert.equal((await editor({ stream: false })).source.subscribed, false);
    assert.equal((await editor({ newDoc: true })).source.subscribed, false);
  });

  it("notes when live updates are unavailable", async () => {
    const { source, state } = await editor();
    source.emit("status", { live: false, reason: "MongoDB is not a replica set" });
    assert.equal(state.changes.note.hidden, false);
    assert.equal(state.changes.note.textContent, "Live updates unavailable: MongoDB is not a replica set");
    source.emit("status", { live: false });
    assert.equal(state.changes.note.textContent, "Live updates unavailable");
    source.emit("status", { live: true });
    assert.equal(state.changes.note.hidden, true);
  });

  it("shows a change made after the document was loaded and before the changes were followed", async () => {
    let current = host();
    const { root, source } = await editor({ doc: () => jsonResponse(current) });
    current = host({ _revision: "r2", label: "Recalibrated" });
    source.emit("open");
    await tick();
    assert.equal(input(root, "label").value, "Recalibrated");
  });

  it("silently updates an unchanged form", async () => {
    const { root, source, state } = await editor();
    source.emit("change", change(host({ _revision: "r2", label: "DMM lab 101 – recalibrated", port: 5030 })));
    assert.equal(input(root, "label").value, "DMM lab 101 – recalibrated");
    assert.equal(input(root, "port").value, "5030");
    assert.deepEqual(tags(root).sort(), ["label", "port"]);
    assert.equal(root.querySelector(".config-updated-tag").textContent, "updated by alice");
    assert.equal(state.changes.banner.hidden, true);
    // The tag is at the end of the label; the next edit of the field removes the mark
    const label = input(root, "port").closest(".field").querySelector(":scope > label");
    assert.equal(label.lastElementChild.className, "merge-updated-tag config-updated-tag");
    type(input(root, "port"), "5031");
    assert.deepEqual(tags(root), ["label"]);
    assert.equal(input(root, "port").closest(".field").classList.contains("config-updated"), false);
    type(input(root, "port"), "5030");
    assert.equal(state.status.textContent, `Updated by alice at ${AT}`);
    assert.equal(state.status.className, "config-status config-status--muted");
    assert.equal(state.heading.textContent, "DMM lab 101 – recalibrated");
    assert.equal(document.querySelector(".breadcrumbs__item--current").textContent, "DMM lab 101 – recalibrated");
    assert.equal(state.doc._revision, "r2");
    assert.equal(state.saveButton.disabled, false);
  });

  it("ignores other documents, its own revision and unknown users", async () => {
    const { root, source, state } = await editor();
    source.emit("change", change(host({ _revision: "r2", label: "X" }), { id: "other" }));
    source.emit("change", change(host({ _revision: "r2", label: "X" }), { slug: "generic-sensors" }));
    source.emit("change", change(host({ label: "X" })));
    source.emit("change", { ...change(host({ label: "X" })), revision: undefined });
    source.emit("change", { op: "update", slug: "hosts", id: HOST_ID, document: null, revision: "r3" });
    assert.equal(input(root, "label").value, "DMM lab 101");
    source.emit("change", change(host({ _revision: "r2", label: "X" }), { user: null, time: null }));
    assert.equal(state.status.textContent, `Updated by ${OUTSIDE} at 15:00:01`);
    assert.equal(root.querySelector(".config-updated-tag").textContent, "updated");
  });

  it("merges a change into an edited form and shows the conflicts", async () => {
    let body = null;
    let stored = host();
    const { root, source, state, fetchFn } = await editor({
      put: (url, init) => jsonResponse((body = { ...stored, ...JSON.parse(init.body), _revision: "r3" })),
    });
    type(input(root, "label"), "DMM lab 101 (bench 2)");
    type(input(root, "port"), "5026");
    type(input(root, "description"), "Mine");
    type(input(root, "hostname"), "10.0.0.9");
    const theirs = host({
      _revision: "r2",
      label: "DMM lab 101 – recalibrated",
      port: 5030,
      reconnect_interval: 10,
      hostname: "10.0.0.9",
    });
    stored = theirs;
    source.emit("change", change(theirs));

    // The field nobody else touched is updated, both changed the same: no conflict
    assert.equal(input(root, "reconnect_interval").value, "10");
    assert.deepEqual(tags(root), ["reconnect_interval"]);
    assert.equal(input(root, "description").value, "Mine");
    const conflicts = [...root.querySelectorAll(".config-conflict")];
    assert.deepEqual(
      conflicts.map((el) => el.querySelector("[name]").name),
      ["label", "port"],
    );
    assert.deepEqual(
      conflicts.map((el) => el.querySelector(".config-theirs").textContent),
      ["alice setDMM lab 101 – recalibratedUse theirsKeep mine", "alice set5030Use theirsKeep mine"],
    );
    assert.equal(input(root, "label").value, "DMM lab 101 (bench 2)");

    // Banner and save state
    assert.equal(state.changes.banner.hidden, false);
    assert.equal(
      state.changes.banner.querySelector(".config-banner__body").textContent,
      `alice changed this sensor host at ${AT} while you were editing. 2 fields you changed were ` +
        "also changed by alice. Pick a value for each before saving. 1 field you did not touch was " +
        "updated to the new value.",
    );
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.status.textContent, "Resolve 2 conflicts to save");
    assert.equal(state.status.className, "config-status config-status--warning");
    assert.equal(await state.requests.save(), null);
    const review = state.changes.banner.querySelector(".config-review");
    assert.equal(review.hidden, false);
    assert.equal(state.changes.banner.querySelector(".config-dismiss").hidden, true);
    click(review);
    assert.equal(document.activeElement, input(root, "port"));

    // Resolve: theirs for the label, mine for the port
    click(conflicts[0].querySelector(".config-use-theirs"));
    assert.equal(input(root, "label").value, "DMM lab 101 – recalibrated");
    assert.equal(state.status.textContent, "Resolve 1 conflict to save");
    assert.equal(state.changes.banner.hidden, false);
    click(conflicts[1].querySelector(".config-keep-mine"));
    assert.equal(root.querySelectorAll(".config-conflict, .config-theirs").length, 0);
    assert.equal(input(root, "port").value, "5026");
    assert.equal(state.status.textContent, "");
    assert.equal(state.saveButton.disabled, false);
    assert.equal(state.changes.banner.hidden, true);

    // The save is a normal save on top of theirs: only the fields that differ from theirs are sent
    await state.requests.save();
    const patch = fetchFn.calls.find((call) => call.init.method === "PATCH");
    assert.equal(patch.init.headers["If-Match"], '"r2"');
    assert.deepEqual(JSON.parse(patch.init.body), { port: 5026, description: "Mine" });
    assert.deepEqual(
      [body.label, body.port, body.reconnect_interval, body.description],
      ["DMM lab 101 – recalibrated", 5026, 10, "Mine"],
    );
    assert.equal(state.changes.banner.hidden, true);
    assert.equal(state.doc._revision, "r3");
  });

  it("dismisses the banner when nothing is pending", async () => {
    const { root, source, state } = await editor();
    type(input(root, "description"), "Mine");
    source.emit("change", change(host({ _revision: "r2", description: "Mine", port: 1 })));
    assert.match(
      state.changes.banner.textContent,
      /1 field you did not touch was updated to the new value\. Your changes are kept/,
    );
    click(state.changes.banner.querySelector(".config-dismiss"));
    assert.equal(state.changes.banner.hidden, true);
  });

  it("updates and resolves conflicts with later changes", async () => {
    const { root, source, state } = await editor();
    type(input(root, "port"), "5026");
    source.emit("change", change(host({ _revision: "r2", port: 5030 })));
    source.emit("change", change(host({ _revision: "r3", port: 5030, label: "L" }))); // the port did not change again
    assert.equal(root.querySelector(".config-theirs code").textContent, "5030");
    source.emit("change", change(host({ _revision: "r4", port: 5031, label: "L" })));
    assert.equal(root.querySelectorAll(".config-theirs").length, 1);
    assert.equal(root.querySelector(".config-theirs code").textContent, "5031");
    source.emit("change", change(host({ _revision: "r5", port: 5026, label: "L" })));
    assert.equal(root.querySelectorAll(".config-theirs").length, 0);
    assert.equal(state.saveButton.disabled, false);
    // A conflict the user resolves by typing: only a value equal to theirs resolves it
    type(input(root, "port"), "5000");
    source.emit("change", change(host({ _revision: "r6", port: 5001, label: "L" })));
    type(input(root, "port"), "5026");
    source.emit("change", change(host({ _revision: "r7", port: 5001, label: "M" })));
    assert.equal(root.querySelectorAll(".config-theirs").length, 1);
    type(input(root, "port"), "5001");
    source.emit("change", change(host({ _revision: "r8", port: 5001, label: "N" })));
    assert.equal(root.querySelectorAll(".config-theirs").length, 0);
  });

  it("takes keys the form does not show and shows values of other types", async () => {
    const { root, source, state } = await editor({ doc: () => jsonResponse(host({ extra: 1 })) });
    state.setRaw(true);
    state.json.rawInput.value = JSON.stringify({ ...JSON.parse(state.json.rawInput.value), extra: 2, port: 1 });
    state.setRaw(false);
    source.emit("change", change(host({ _revision: "r2", extra: 3, port: 2 })));
    assert.equal(JSON.parse(state.json.preview.textContent).extra, 3);
    assert.equal(root.querySelector(".config-theirs code").textContent, "2");
    assert.equal(displayValue(null), "none");
    assert.equal(displayValue(undefined), "none");
    assert.equal(displayValue({ a: 1 }), '{"a":1}');
    assert.equal(displayValue("x"), "x");
    assert.equal(bannerSummary("x"), "Your changes are kept and will be saved on top of the new version.");
    assert.equal(
      bannerSummary("x", { conflicts: 1, taken: 2 }),
      "1 field you changed was also changed by x. Pick a value for each before saving. 2 fields you " +
        "did not touch were updated to the new value.",
    );
  });

  it("discards the edits and loads theirs", async () => {
    const { root, source, state } = await editor();
    type(input(root, "port"), "5026");
    source.emit("change", change(host({ _revision: "r2", port: 5030, label: "Theirs" })));
    click(state.changes.banner.querySelector(".config-discard"));
    assert.equal(input(root, "port").value, "5030");
    assert.equal(input(root, "label").value, "Theirs");
    assert.equal(root.querySelectorAll(".config-theirs").length, 0);
    assert.equal(state.changes.banner.hidden, true);
    assert.equal(state.saveButton.disabled, false);
    // Back to a clean state: the next change is silent
    source.emit("change", change(host({ _revision: "r3", port: 5031, label: "Theirs" })));
    assert.equal(state.changes.banner.hidden, true);
  });

  it("keeps the focus and caret of the field being typed in", async () => {
    const { root, source } = await editor();
    const hostname = input(root, "hostname");
    hostname.focus();
    hostname.setSelectionRange(3, 3);
    source.emit("change", change(host({ _revision: "r2", hostname: "192.168.1.51", label: "Other" })));
    const replaced = input(root, "hostname");
    assert.equal(replaced.value, "192.168.1.51");
    assert.equal(document.activeElement, replaced);
    assert.deepEqual([replaced.selectionStart, replaced.selectionEnd], [3, 3]);
    // Typing in a field: it is not replaced at all
    const label = input(root, "label");
    label.focus();
    type(label, "Mine");
    source.emit("change", change(host({ _revision: "r3", hostname: "192.168.1.51", label: "Other", port: 1 })));
    assert.equal(document.activeElement, label);
  });

  it("disables saving when the document was deleted", async () => {
    const { root, source, state } = await editor();
    source.emit("change", {
      op: "delete",
      slug: "hosts",
      id: HOST_ID,
      document: null,
      revision: null,
      user: null,
      time: TIME,
    });
    assert.equal(state.changes.deletedAlert.hidden, false);
    assert.match(
      state.changes.deletedAlert.textContent,
      new RegExp(`^Someone outside the web UI deleted this sensor host at ${AT}\\.`),
    );
    assert.equal(state.saveButton.disabled, true);
    assert.equal(root.querySelector(".config-delete").disabled, true);
    assert.equal(root.querySelector(".config-delete").hidden, false);
    source.emit("change", change(host({ _revision: "r2", label: "X" })));
    assert.equal(input(root, "label").value, "DMM lab 101");
    assert.equal(await state.requests.save(), null);
  });

  it("starts a sentence about a user deleted since with a capital", async () => {
    const { source, state } = await editor();
    source.emit("change", { ...change(host({ _revision: "r2", label: "X" })), user: DELETED_USER });
    assert.equal(state.status.textContent, `Updated by ${DELETED_USER} at ${AT}`);
    source.emit("change", {
      op: "delete",
      slug: "hosts",
      id: HOST_ID,
      document: null,
      revision: null,
      user: DELETED_USER,
      time: TIME,
    });
    assert.match(
      state.changes.deletedAlert.textContent,
      new RegExp(`^A deleted user deleted this sensor host at ${AT}\\.`),
    );
  });

  it("uses the browser clock by default", async () => {
    const { source, state } = await editor({ now: null });
    source.emit("change", change(host({ _revision: "r2", label: "X" }), { time: null }));
    assert.match(state.status.textContent, /^Updated by alice at \d\d:\d\d:\d\d$/);
  });

  it("names the user who deleted it", async () => {
    const { source, state } = await editor({ stream: true });
    source.emit("change", {
      op: "delete",
      slug: "hosts",
      id: HOST_ID,
      document: null,
      revision: null,
      user: "bob",
      time: TIME,
    });
    assert.match(state.changes.deletedAlert.textContent, /^bob deleted/);
  });

  it("clears an earlier status when the document is deleted", async () => {
    const { source, state } = await editor({ stream: true });
    state.status.textContent = "Saved";
    source.emit("change", {
      op: "delete",
      slug: "hosts",
      id: HOST_ID,
      document: null,
      revision: null,
      user: "bob",
      time: TIME,
    });
    assert.equal(state.status.textContent, "");
  });
});

describe("config editor: conditional writes", () => {
  it("handles a 412 on save like a change", async () => {
    let changedBy = "alice";
    let port = 5030;
    const { root, state, fetchFn } = await editor({
      put: () =>
        jsonResponse(
          {
            error: "The document was changed by someone else.",
            details: { document: host({ _revision: "r2", port }), changed_by: changedBy },
          },
          412,
        ),
    });
    type(input(root, "port"), "5026");
    assert.equal(await state.requests.save(), null);
    assert.equal(fetchFn.calls.find((call) => call.init.method === "PATCH").init.headers["If-Match"], '"r1"');
    assert.equal(state.alert.hidden, true);
    assert.match(
      state.changes.banner.textContent,
      new RegExp(
        `^alice changed this sensor host at 15:00:01 while you were editing\\. 1 field you changed ` +
          `was also changed by alice\\.`,
      ),
    );
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.doc._revision, "r2");
    click(root.querySelector(".config-keep-mine"));
    changedBy = null;
    port = 5031;
    type(input(root, "port"), "5027");
    await state.requests.save();
    assert.match(state.changes.banner.textContent, /^Someone changed this sensor host/);
    assert.equal(root.querySelector(".config-theirs__who").textContent, "someone set");
  });

  it("shows a 412 without document as an error", async () => {
    const { root, state } = await editor({ put: () => jsonResponse({ error: "Precondition failed." }, 412) });
    type(input(root, "label"), "Mine");
    await state.requests.save();
    assert.equal(state.alert.textContent, "Precondition failed.");
  });

  it("sends no If-Match for documents without revision", async () => {
    const { root, state, fetchFn } = await editor({
      doc: () => jsonResponse(host({ _revision: undefined })),
      put: (url, init) => jsonResponse({ ...host(), ...JSON.parse(init.body) }),
    });
    type(input(root, "label"), "Mine");
    await state.requests.save();
    assert.equal("If-Match" in fetchFn.calls.find((call) => call.init.method === "PATCH").init.headers, false);
  });

  it("sends nothing if nothing changed, like the settings page", async () => {
    const { root, state, fetchFn } = await editor({ put: () => assert.fail("nothing to send") });
    assert.equal(await state.requests.save(), null);
    assert.equal(state.status.textContent, NO_CHANGES);
    assert.equal(state.status.className, "config-status");
    // Changed and changed back: nothing to save either
    type(input(root, "label"), "Mine");
    type(input(root, "label"), host().label);
    assert.equal(await state.requests.save(), null);
    assert.equal(fetchFn.calls.filter((call) => call.init.method).length, 0);
  });

  it("replaces the document with PUT if a field was removed", async () => {
    const { root, state, fetchFn } = await editor({
      put: (url, init) => jsonResponse({ ...JSON.parse(init.body), id: HOST_ID, _revision: "r2" }),
    });
    // A field the form does not show, removed in the raw JSON: a PATCH would keep it
    state.base = { ...state.base, extra: "x" };
    type(input(root, "label"), "Mine");
    await state.requests.save();
    const put = fetchFn.calls.find((call) => call.init.method);
    assert.equal(put.init.method, "PUT");
    assert.equal(put.init.headers["If-Match"], '"r1"');
    assert.equal("extra" in JSON.parse(put.init.body), false);
    assert.equal(JSON.parse(put.init.body).label, "Mine");
    assert.equal(JSON.parse(put.init.body).port, host().port);
    assert.equal(state.status.textContent, "Saved");
  });

  it("deletes with If-Match and shows a 412 like a change", async () => {
    let status = 412;
    const { state, fetchFn, location } = await editor({
      put: () =>
        status === 412
          ? jsonResponse(
              {
                error: "Changed.",
                details: { document: host({ _revision: "r2", label: "New" }), changed_by: "alice" },
              },
              412,
            )
          : jsonResponse(undefined, 204),
    });
    assert.equal(await state.requests.remove(), false);
    assert.equal(fetchFn.calls.find((call) => call.init.method === "DELETE").init.headers["If-Match"], '"r1"');
    assert.equal(state.heading.textContent, "New");
    assert.equal(state.status.textContent, `Updated by alice at 15:00:01`);
    status = 204;
    assert.equal(await state.requests.remove(), true);
    assert.equal(fetchFn.calls.filter((call) => call.init.method === "DELETE").at(-1).init.headers["If-Match"], '"r2"');
    assert.deepEqual(location.replaced, ["/config/hosts/"]);
  });

  it("holds back events while saving", async () => {
    let release;
    const { root, source, state } = await editor({
      put: (url, init) =>
        new Promise(
          (resolve) =>
            (release = () => resolve(jsonResponse({ ...host(), ...JSON.parse(init.body), _revision: "r2" }))),
        ),
    });
    type(input(root, "label"), "Mine");
    const saving = state.requests.save();
    await tick();
    assert.equal(state.saveButton.disabled, true);
    source.emit("change", change(host({ _revision: "r2", label: "Mine" }), { user: "me" })); // the own save
    source.emit("change", change(host({ _revision: "r3", label: "Mine", port: 1 })));
    assert.equal(input(root, "port").value, "5025");
    release();
    await saving;
    assert.equal(input(root, "port").value, "1");
    assert.equal(state.status.textContent, `Updated by alice at ${AT}`);
    assert.equal(state.doc._revision, "r3");
  });

  it("does not show the own deletion as deleted by someone", async () => {
    let release;
    const { source, state, location } = await editor({
      put: () => new Promise((resolve) => (release = () => resolve(jsonResponse(undefined, 204)))),
    });
    const removing = state.requests.remove();
    await tick();
    assert.equal(state.saveButton.disabled, true);
    source.emit("change", { op: "delete", slug: "hosts", id: HOST_ID, user: "me", time: TIME });
    release();
    assert.equal(await removing, true);
    // Before the page has left
    source.emit("change", { op: "delete", slug: "hosts", id: HOST_ID, user: "me", time: TIME });
    assert.equal(state.changes.deletedAlert.hidden, true);
    assert.deepEqual(location.replaced, ["/config/hosts/"]);
  });

  it("replays the events held back while deleting, if deleting failed", async () => {
    let release;
    const { root, source, state } = await editor({
      put: () => new Promise((resolve) => (release = () => resolve(jsonResponse({ error: "Down" }, 503)))),
    });
    const removing = state.requests.remove();
    await tick();
    source.emit("change", change(host({ _revision: "r2", port: 6 })));
    assert.equal(input(root, "port").value, "5025");
    release();
    assert.equal(await removing, false);
    assert.equal(input(root, "port").value, "6");
    assert.equal(state.alert.textContent, "Down");
    assert.equal(state.saveButton.disabled, false);
  });

  it("reloads after a 412 if events arrived while deleting", async () => {
    let release;
    const { source, state, fetchFn } = await editor({
      doc: () => jsonResponse(host({ _revision: "r3", port: 7 })),
      put: () =>
        new Promise(
          (resolve) =>
            (release = () =>
              resolve(
                jsonResponse(
                  { error: "Changed.", details: { document: host({ _revision: "r2", port: 6 }), changed_by: "alice" } },
                  412,
                ),
              )),
        ),
    });
    state.doc._revision = "r1";
    const removing = state.requests.remove();
    await tick();
    source.emit("change", change(host({ _revision: "r2", port: 6 })));
    release();
    assert.equal(await removing, false);
    await tick();
    assert.equal(fetchFn.calls.filter((call) => !call.init?.method && call.url === URL).length, 2);
    assert.equal(state.doc._revision, "r3");
  });

  it("reloads after a 412 if events arrived while saving", async () => {
    let release;
    let current = host({ _revision: "r3", port: 7 });
    const { root, source, state } = await editor({
      doc: () => jsonResponse(current),
      put: () =>
        new Promise(
          (resolve) =>
            (release = () =>
              resolve(
                jsonResponse(
                  { error: "Changed.", details: { document: host({ _revision: "r2", port: 6 }), changed_by: "alice" } },
                  412,
                ),
              )),
        ),
    });
    // The editor loaded r3 (current); reset to r1 for the race
    state.doc._revision = "r1";
    type(input(root, "label"), "Mine");
    const saving = state.requests.save();
    await tick();
    source.emit("change", change(host({ _revision: "r2", port: 6 })));
    release();
    await saving;
    await tick();
    assert.equal(state.doc._revision, "r3");
    assert.equal(input(root, "port").value, "7");
    // A failed save without 412 replays the queue
    current = host({ _revision: "r3", port: 7 });
  });

  it("replays queued events after other save errors", async () => {
    let release;
    const { root, source, state } = await editor({
      put: () => new Promise((resolve) => (release = () => resolve(jsonResponse({ error: "Down" }, 503)))),
    });
    type(input(root, "label"), "Mine");
    const saving = state.requests.save();
    await tick();
    source.emit("change", change(host({ _revision: "r2", port: 6 })));
    release();
    await saving;
    assert.equal(input(root, "port").value, "6");
    assert.equal(state.alert.textContent, "Down");
  });
});

describe("config editor: back button", () => {
  it("loads the document again when the browser restores the page", async () => {
    let current = host();
    const win = new globalThis.window.EventTarget();
    const { root, state } = await editor({ doc: () => jsonResponse(current), window: win });
    current = host({ _revision: "r2", label: "Saved label" });
    win.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    await tick();
    await tick();
    assert.equal(input(root, "label").value, "Saved label");
    assert.equal(state.doc._revision, "r2");
  });
});

describe("config editor: reset and raw JSON", () => {
  it("reloads the document on reset", async () => {
    let response = () => jsonResponse(host());
    const { root, source, state, fetchFn } = await editor({ doc: () => response() });
    source.emit("reset", {});
    await tick();
    assert.equal(state.status.textContent, ""); // same revision
    response = () => jsonResponse(host({ _revision: "r2", label: "Reloaded" }));
    source.emit("error");
    source.emit("open"); // a reconnect is a reset
    await tick();
    assert.equal(input(root, "label").value, "Reloaded");
    assert.equal(state.status.textContent, "Updated by someone at 15:00:01");
    response = () => jsonResponse({ error: "Down" }, 503);
    source.emit("reset", {});
    await tick();
    assert.equal(state.changes.deletedAlert.hidden, true);
    response = () => jsonResponse({ error: "Not found." }, 404);
    source.emit("reset", {});
    await tick();
    assert.match(state.changes.deletedAlert.textContent, /^Someone deleted this sensor host at 15:00:01/);
    source.emit("reset", {});
    await tick();
    assert.equal(fetchFn.calls.filter((call) => call.url === URL).length, 6);
  });

  it("does not merge a reload once the document was deleted", async () => {
    let release;
    const { source, state } = await editor({
      doc: () => (release ? new Promise((resolve) => (release = resolve)) : jsonResponse(host())),
    });
    release = true;
    source.emit("reset", {});
    await tick();
    source.emit("change", { op: "delete", slug: "hosts", id: HOST_ID, user: "bob", time: TIME });
    release(jsonResponse(host({ _revision: "r2" })));
    await tick();
    assert.equal(state.doc._revision, "r1");
  });

  it("queues a reset while saving", async () => {
    let release;
    let response = host();
    const { root, source, state, fetchFn } = await editor({
      doc: () => jsonResponse(response),
      put: (url, init) =>
        new Promise(
          (resolve) =>
            (release = () => resolve(jsonResponse({ ...host(), ...JSON.parse(init.body), _revision: "r2" }))),
        ),
    });
    type(input(root, "label"), "Mine");
    const saving = state.requests.save();
    await tick();
    source.emit("reset", {});
    await tick();
    assert.equal(fetchFn.calls.filter((call) => call.url === URL && !call.init.method).length, 1);
    response = host({ _revision: "r2" });
    release();
    await saving;
    await tick();
    assert.equal(fetchFn.calls.filter((call) => call.url === URL && !call.init.method).length, 2);
    assert.equal(state.status.textContent, "Saved");
  });

  it("does not merge a reload that was answered before the own save", async () => {
    let answer;
    let stored = host();
    const { root, source, state, fetchFn } = await editor({
      doc: () => (answer === undefined ? jsonResponse(stored) : new Promise((resolve) => answer.push(resolve))),
      put: (url, init) => {
        stored = { ...host(), ...JSON.parse(init.body), _revision: "r2" };
        return jsonResponse(stored);
      },
    });
    answer = [];
    source.emit("reset", {}); // the answer is on its way with the document as it was
    await tick();
    const before = jsonResponse(stored);
    type(input(root, "label"), "Mine");
    await state.requests.save();
    answer.shift()(before);
    await tick();
    assert.equal(input(root, "label").value, "Mine");
    assert.equal(state.status.textContent, "Saved");
    // The document is loaded once more, as it is after the save
    answer.shift()(jsonResponse(stored));
    await tick();
    assert.equal(state.doc._revision, "r2");
    assert.equal(fetchFn.calls.filter((call) => call.url === URL && !call.init.method).length, 3);
  });

  it("loads the document again if a request started while it was reloaded", async () => {
    let answer;
    let release;
    let stored = host();
    const { root, source, state } = await editor({
      doc: () => (answer === undefined ? jsonResponse(stored) : new Promise((resolve) => answer.push(resolve))),
      put: (url, init) =>
        new Promise((resolve) => {
          release = () => {
            stored = { ...host(), ...JSON.parse(init.body), _revision: "r2" };
            resolve(jsonResponse(stored));
          };
        }),
    });
    answer = [];
    source.emit("reset", {});
    await tick();
    type(input(root, "label"), "Mine");
    const saving = state.requests.save();
    await tick();
    answer.shift()(jsonResponse(host()));
    await tick();
    release();
    await saving;
    await tick();
    answer.shift()(jsonResponse(stored));
    await tick();
    assert.equal(input(root, "label").value, "Mine");
    assert.equal(state.status.textContent, "Saved");
  });

  it("leaves raw mode to merge a change", async () => {
    const { root, source, state } = await editor();
    state.setRaw(true);
    state.json.rawInput.value = JSON.stringify({ ...JSON.parse(state.json.rawInput.value), port: 1 });
    source.emit("change", change(host({ _revision: "r2", port: 2 })));
    assert.equal(state.json.raw, false);
    assert.equal(root.querySelector(".config-theirs code").textContent, "2");
  });

  it("keeps invalid raw JSON, blocks saving and merges once it parses", async () => {
    const { root, source, state } = await editor();
    state.setRaw(true);
    const raw = JSON.parse(state.json.rawInput.value);
    state.json.rawInput.value = "{";
    source.emit("change", change(host({ _revision: "r2", port: 2, label: "Theirs" })));
    assert.equal(state.json.raw, true);
    assert.equal(state.changes.banner.hidden, false);
    assert.match(state.changes.banner.textContent, /Your raw JSON could not be parsed/);
    assert.equal(state.saveButton.disabled, true);
    assert.equal(state.status.textContent, "Fix the raw JSON to compare the changes");
    assert.equal(await state.requests.save(), null);
    click(state.json.rawToggle); // still invalid
    assert.equal(state.json.raw, true);
    state.json.rawInput.value = JSON.stringify({ ...raw, port: 1 });
    click(state.json.rawToggle);
    assert.equal(state.json.raw, false);
    assert.equal(input(root, "label").value, "Theirs");
    assert.equal(root.querySelector(".config-theirs code").textContent, "2");
    assert.equal(state.status.textContent, "Resolve 1 conflict to save");
    // Back to raw and to the form again: the conflict box is shown again
    click(state.json.rawToggle);
    click(state.json.rawToggle);
    assert.equal(root.querySelectorAll(".config-theirs").length, 1);
  });

  it("discards invalid raw JSON and loads theirs", async () => {
    const { root, source, state } = await editor();
    state.setRaw(true);
    state.json.rawInput.value = "{";
    source.emit("change", change(host({ _revision: "r2", label: "Theirs" })));
    click(state.changes.banner.querySelector(".config-discard"));
    assert.equal(state.json.raw, false);
    assert.equal(input(root, "label").value, "Theirs");
    assert.equal(state.doc._revision, "r2");
    assert.equal(state.saveButton.disabled, false);
    assert.equal(state.status.textContent, "");
  });
});
