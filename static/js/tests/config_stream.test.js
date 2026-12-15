import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { buildForm } from "../config/form.js";
import { canonical, changedFields, sameValue, threeWay } from "../config/merge.js";
import { CLOSED_REASON, LOST_REASON, applyChange, clockTime, debounce, openConfigStream } from "../config/stream.js";
import { collectionOf, documentsOf } from "./config_fixtures.js";
import { FakeEventSource } from "./helpers.js";

afterEach(() => {
  FakeEventSource.instances = [];
  document.body.replaceChildren();
});

describe("config stream client", () => {
  it("does nothing without URL or EventSource", () => {
    assert.equal(openConfigStream("", { EventSourceClass: FakeEventSource }), null);
    assert.equal(openConfigStream("/s/", { EventSourceClass: undefined }), null);
    assert.equal(FakeEventSource.instances.length, 0);
  });

  it("dispatches status, change and reset events", () => {
    const seen = [];
    const stream = openConfigStream("/api/config/stream/", {
      EventSourceClass: FakeEventSource,
      onStatus: (status) => seen.push(["status", status]),
      onChange: (change) => seen.push(["change", change.op]),
      onReset: () => seen.push(["reset"]),
    });
    const [source] = FakeEventSource.instances;
    assert.equal(source.url, "/api/config/stream/");
    assert.equal(stream.source, source);
    source.emit("open");
    source.emit("status", { live: true });
    source.emit("status", "not json");
    source.emit("change", { op: "update", slug: "hosts", id: "x" });
    source.emit("change", { op: "update" }); // no collection: ignored
    source.emit("change", "{");
    source.emit("reset", {});
    assert.deepEqual(seen, [["status", { live: true }], ["change", "update"], ["reset"]]);
    stream.close();
    assert.equal(source.closed, true);
  });

  it("reports a lost connection and treats the reconnect as a reset", () => {
    const seen = [];
    openConfigStream("/s/", {
      EventSourceClass: FakeEventSource,
      onStatus: (status) => seen.push(status),
      onReset: () => seen.push("reset"),
    });
    const [source] = FakeEventSource.instances;
    source.emit("error");
    source.emit("open");
    source.emit("open"); // no second reset
    source.close();
    source.emit("error");
    assert.deepEqual(seen, [{ live: false, reason: LOST_REASON }, "reset", { live: false, reason: CLOSED_REASON }]);
  });

  it("has no-op callbacks by default", () => {
    openConfigStream("/s/", { EventSourceClass: FakeEventSource });
    const [source] = FakeEventSource.instances;
    source.emit("error");
    source.emit("open");
    source.emit("status", { live: true });
    source.emit("change", { op: "delete", slug: "hosts", id: "x" });
    source.emit("reset");
    const original = globalThis.EventSource;
    globalThis.EventSource = FakeEventSource;
    try {
      assert.ok(openConfigStream("/s/").source instanceof FakeEventSource);
    } finally {
      globalThis.EventSource = original;
    }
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
    tf.el.querySelectorAll("[name='config.key']")[1].focus();
    tf.replace("config", {});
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
