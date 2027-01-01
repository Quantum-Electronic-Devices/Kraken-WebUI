import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { buildForm } from "../config/form.js";
import { clockTime } from "../lib/conflicts.js";
import { canonical, changedFields, sameValue, threeWay } from "../lib/merge.js";
import {
  CLOSED_REASON,
  CONFIG_CHANGES,
  LOST_REASON,
  applyChange,
  debounce,
  openConfigStream,
} from "../config/stream.js";
import { collectionOf, documentsOf } from "./config_fixtures.js";
import { FakeLiveSocket } from "./helpers.js";

afterEach(() => {
  document.body.replaceChildren();
});

describe("config stream client", () => {
  it("does nothing without a socket", () => {
    assert.equal(openConfigStream(null), null);
  });

  it("dispatches status, change, rows and reset events", () => {
    const socket = new FakeLiveSocket();
    const seen = [];
    const stream = openConfigStream(socket, {
      onStatus: (status) => seen.push(["status", status]),
      onChange: (change) => seen.push(["change", change.op]),
      onRows: (id) => seen.push(["rows", id]),
      onReset: () => seen.push(["reset"]),
    });
    assert.deepEqual(socket.listens, [[CONFIG_CHANGES, {}]]);
    socket.setState("open");
    socket.emit(CONFIG_CHANGES, "status", { live: true });
    socket.emit(CONFIG_CHANGES, "status", null);
    socket.emit(CONFIG_CHANGES, "change", { op: "update", slug: "hosts", id: "x" });
    socket.emit(CONFIG_CHANGES, "change", { op: "update" }); // no collection: ignored
    socket.emit(CONFIG_CHANGES, "change", null);
    socket.emit(CONFIG_CHANGES, "rows", { id: "x" });
    socket.emit(CONFIG_CHANGES, "rows", null);
    socket.emit(CONFIG_CHANGES, "reset", {});
    socket.emit(CONFIG_CHANGES, "other", {});
    assert.deepEqual(seen, [["status", { live: true }], ["reset"], ["change", "update"], ["rows", "x"], ["reset"]]);
    stream.close();
    assert.equal(socket.listeners.size, 0);
    assert.equal(socket.stateListeners.size, 0);
  });

  it("loads again once the server follows the changes, at first and after each loss", () => {
    const socket = new FakeLiveSocket();
    const seen = [];
    openConfigStream(socket, {
      onStatus: ({ live, reason }) => seen.push(live || reason),
      onReset: () => seen.push("reset"),
    });
    const status = (live, reason) => socket.emit(CONFIG_CHANGES, "status", { live, reason });
    socket.setState("open");
    assert.deepEqual(seen, []); // the server answers the subscription with the status
    status(true);
    status(false, "MongoDB");
    status(true);
    assert.deepEqual(seen.splice(0), [true, "reset", "MongoDB", true]);
    socket.setState("lost");
    socket.setState("open");
    status(true);
    assert.deepEqual(seen.splice(0), [LOST_REASON, true, "reset"]);
    socket.setState("expired");
    assert.deepEqual(seen, [CLOSED_REASON]);
  });

  it("has no-op callbacks by default", () => {
    const socket = new FakeLiveSocket();
    openConfigStream(socket);
    socket.setState("lost");
    socket.setState("open");
    socket.emit(CONFIG_CHANGES, "status", { live: true });
    socket.emit(CONFIG_CHANGES, "change", { op: "delete", slug: "hosts", id: "x" });
    socket.emit(CONFIG_CHANGES, "rows", { id: "x" });
    socket.emit(CONFIG_CHANGES, "reset", {});
  });
});

describe("config stream helpers", () => {
  it("applies changes to a list of documents", () => {
    const docs = [
      { id: "a", v: 1 },
      { id: "b", v: 1 },
    ];
    assert.deepEqual(applyChange(docs, { op: "update", id: "a", document: { id: "a", v: 2 } }), [
      { id: "a", v: 2 },
      { id: "b", v: 1 },
    ]);
    assert.deepEqual(applyChange(docs, { op: "insert", id: "c", document: { id: "c" } }), [...docs, { id: "c" }]);
    assert.deepEqual(applyChange(docs, { op: "delete", id: "a", document: null }), [{ id: "b", v: 1 }]);
    assert.deepEqual(applyChange(docs, { op: "update", id: "a", document: null }), [{ id: "b", v: 1 }]);
    assert.equal(docs[0].v, 1);
  });

  it("formats clock and relative times", () => {
    const date = new Date(2026, 11, 4, 9, 5, 7);
    assert.equal(clockTime(date.toISOString()), "09:05:07");
    assert.equal(clockTime(null, date), "09:05:07");
    assert.equal(clockTime("nonsense", date), "09:05:07");
    assert.match(clockTime(null), /^\d\d:\d\d:\d\d$/);
  });

  it("debounces calls", () => {
    const timers = [];
    const cleared = [];
    let calls = 0;
    const run = debounce(() => (calls += 1), 500, {
      setTimeoutFn: (fn, delay) => timers.push({ fn, delay }) && timers.length,
      clearTimeoutFn: (id) => cleared.push(id),
    });
    run();
    run();
    assert.deepEqual(cleared, [1]);
    assert.equal(timers[1].delay, 500);
    timers[1].fn();
    assert.equal(calls, 1);
    run();
    assert.deepEqual(cleared, [1]); // the timer had fired
    const real = debounce(() => {}, 1);
    real();
    real();
  });
});

describe("three-way merge", () => {
  it("compares JSON values regardless of the key order", () => {
    assert.equal(canonical({ b: 1, a: [1, { d: null, c: undefined }] }), '{"a":[1,{"d":null}],"b":1}');
    assert.equal(sameValue({ a: 1, b: 2 }, { b: 2, a: 1 }), true);
    assert.equal(sameValue(undefined, null), false);
    assert.equal(sameValue(undefined, undefined), true);
  });

  it("classifies the fields", () => {
    const base = { a: 1, b: 1, c: 1, d: 1, e: 1 };
    const theirs = { a: 2, b: 1, c: 2, d: 3, e: 1, f: 1 };
    const mine = { a: 1, b: 2, c: 2, d: 4, e: 1 };
    assert.deepEqual(threeWay(base, theirs, mine), {
      take: ["a", "f"],
      keep: ["b"],
      same: ["c"],
      conflicts: ["d"],
      dirty: true,
    });
    assert.equal(threeWay(base, theirs, base).dirty, false);
  });

  it("finds the fields to save", () => {
    const base = { a: 1, b: { c: 1, d: 2 }, e: 1, f: undefined };
    assert.deepEqual(changedFields(base, { b: { d: 2, c: 1 }, e: 2, g: null }), {
      changes: { e: 2, g: null },
      removed: ["a"],
    });
    assert.deepEqual(changedFields(base, base), { changes: {}, removed: [] });
  });
});

describe("form: replacing a field", () => {
  const host = () => ({ ...documentsOf("hosts")[0], _revision: "r1", extra: 1 });

  it("rebuilds one control in place and keeps the focus and caret", () => {
    let changes = 0;
    const form = buildForm(collectionOf("hosts"), host(), { onChange: () => (changes += 1) });
    document.body.append(form.el);
    assert.equal("_revision" in form.read().value, false);
    const label = form.el.querySelector("[name=label]");
    label.focus();
    label.setSelectionRange(2, 4);
    const control = form.replace("label", "DMM lab 101 – recalibrated");
    assert.equal(form.control("label"), control);
    const input = form.el.querySelector("[name=label]");
    assert.notEqual(input, label);
    assert.equal(input.value, "DMM lab 101 – recalibrated");
    assert.equal(document.activeElement, input);
    assert.deepEqual([input.selectionStart, input.selectionEnd], [2, 4]);
    assert.equal(changes, 1);
    // A select has no caret; the focus moves to the new select
    form.el.querySelector("[name=node_id]").focus();
    form.replace("node_id", null);
    assert.equal(document.activeElement, form.el.querySelector("[name=node_id]"));
    assert.equal(form.read().value.node_id, "00000000-0000-0000-0000-000000000000");
    // Not focused: the focus stays where it is
    form.replace("port", 5030);
    assert.equal(document.activeElement, form.el.querySelector("[name=node_id]"));
    assert.equal(form.read().value.port, 5030);
    // A missing value falls back to the initial value
    form.replace("description", undefined);
    assert.equal(form.read().value.description, "");
  });

  it("finds inputs without name by their label", () => {
    const form = buildForm(collectionOf("hosts"), host());
    document.body.append(form.el);
    const select = form.el.querySelector("[name=node_id]");
    select.value = "__other__";
    select.dispatchEvent(new Event("change"));
    const other = form.control("node_id").el.querySelector("input[aria-label]");
    other.value = "abc";
    other.focus();
    other.setSelectionRange(1, 2);
    form.replace("node_id", "11111111-2222-3333-4444-555555555555");
    const input = form.control("node_id").el.querySelector("input[aria-label]");
    assert.equal(document.activeElement, input);
    assert.deepEqual([input.selectionStart, input.selectionEnd], [1, 2]);
    // The focused list item is gone: the focus is lost
    const tf = buildForm(collectionOf("tinkerforge-sensors"), documentsOf("tinkerforge-sensors")[0]);
    document.body.append(tf.el);
    tf.el.querySelectorAll("[name='channels.key']")[1].focus();
    tf.replace("channels", []);
    assert.equal(tf.el.contains(document.activeElement), false);
  });

  it("replaces keys the schema does not describe", () => {
    const form = buildForm(collectionOf("hosts"), host());
    assert.equal(form.replace("extra", 2), null);
    assert.equal(form.read().value.extra, 2);
    form.replace("extra", undefined);
    assert.equal("extra" in form.read().value, false);
    assert.equal(form.control("nope"), undefined);
  });
});
