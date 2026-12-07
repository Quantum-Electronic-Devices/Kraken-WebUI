import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { UNAVAILABLE, liveText, newerChange, readLast, showLive } from "../lib/live_line.js";
import { formatDateTime } from "../lib/format.js";

const AT = "2026-12-07T13:02:00Z";

function line(attributes = {}) {
  const el = document.createElement("p");
  for (const [name, value] of Object.entries(attributes)) {
    el.setAttribute(name, value);
  }
  return el;
}

describe("live line", () => {
  it("describes the state with the absolute time of the last change", () => {
    assert.equal(liveText({ live: false }, { at: AT, user: "a" }), UNAVAILABLE);
    assert.equal(liveText({ live: true }, null), "Live");
    assert.equal(
      liveText({ live: true }, { at: AT, user: "alice", outside: true }),
      `Live · last change ${formatDateTime(AT)} by alice`,
    );
    assert.equal(
      liveText({ live: true }, { at: AT, user: null, outside: true }),
      `Live · last change ${formatDateTime(AT)} outside the web UI`,
    );
    assert.equal(
      liveText({ live: true }, { at: AT, user: null, outside: false }),
      `Live · last change ${formatDateTime(AT)}`,
    );
  });

  it("reads the last change the server rendered", () => {
    assert.equal(readLast(null), null);
    assert.equal(readLast(line()), null);
    assert.deepEqual(readLast(line({ "data-last-at": AT, "data-last-user": "alice" })), {
      at: AT,
      user: "alice",
      outside: false,
    });
    assert.deepEqual(readLast(line({ "data-last-at": AT, "data-last-outside": "" })), {
      at: AT,
      user: null,
      outside: true,
    });
    assert.deepEqual(readLast(line({ "data-last-at": AT })), { at: AT, user: null, outside: false });
  });

  it("picks the newer change", () => {
    const old = { at: "2026-12-01T00:00:00Z" };
    const recent = { at: AT };
    assert.equal(newerChange(null, null), null);
    assert.equal(newerChange(old, null), old);
    assert.equal(newerChange(null, recent), recent);
    assert.equal(newerChange(old, recent), recent);
    assert.equal(newerChange(recent, old), recent);
  });

  it("shows the state on the line", () => {
    const el = line({ class: "live-line status-dot" });
    showLive(el, { live: true }, null, "hint");
    assert.deepEqual([el.textContent, el.className, el.title], ["Live", "live-line status-dot status-dot--ok", "hint"]);
    showLive(el, { live: false, reason: "down" }, null, "hint");
    assert.deepEqual(
      [el.textContent, el.className, el.title],
      [UNAVAILABLE, "live-line status-dot status-dot--error", "down"],
    );
    showLive(el, { live: false }, null, "hint");
    assert.equal(el.title, "");
  });
});
