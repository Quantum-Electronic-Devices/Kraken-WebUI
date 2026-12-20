import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  LOST_REASON,
  UNAVAILABLE,
  findLiveLine,
  followConnection,
  lastChange,
  liveText,
  newerChange,
  readLast,
  readStatus,
  showLive,
  showRendered,
} from "../lib/live_line.js";
import { formatDateTime } from "../lib/format.js";
import { FakeLiveSocket } from "./helpers.js";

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

  it("adds the last change to the line the server rendered", () => {
    showRendered(null);
    const el = line({
      class: "live-line status-dot status-dot--ok",
      title: "hint",
      "data-last-at": AT,
      "data-last-user": "alice",
    });
    el.textContent = "Live";
    showRendered(el);
    assert.deepEqual(
      [el.textContent, el.className, el.title],
      [`Live · last change ${formatDateTime(AT)} by alice`, "live-line status-dot status-dot--ok", "hint"],
    );
    const down = line({ class: "live-line status-dot status-dot--error", title: "down", "data-last-at": AT });
    down.textContent = UNAVAILABLE;
    showRendered(down);
    assert.deepEqual(
      [down.textContent, down.className, down.title],
      [UNAVAILABLE, "live-line status-dot status-dot--error", "down"],
    );
  });

  it("finds the line the server rendered, or makes a green one", () => {
    const made = findLiveLine(document);
    assert.deepEqual(
      [made.id, made.className, made.getAttribute("role"), made.textContent, made.isConnected],
      ["live-line", "live-line status-dot status-dot--ok", "status", "Live", false],
    );
    document.body.append(made);
    assert.equal(findLiveLine(document), made);
    made.remove();
  });

  it("reads the status the server rendered", () => {
    assert.deepEqual(readStatus(line({ class: "live-line status-dot status-dot--ok", title: "hint" })), {
      live: true,
      reason: "hint",
    });
    assert.deepEqual(readStatus(line({ class: "live-line status-dot status-dot--error", title: "down" })), {
      live: false,
      reason: "down",
    });
  });

  it("describes the last change of a response", () => {
    assert.equal(lastChange({ updated_at: null, updated_by: null }), null);
    assert.deepEqual(lastChange({ updated_at: AT, updated_by: "alice" }), { at: AT, user: "alice", outside: false });
    assert.deepEqual(lastChange({ updated_at: AT }), { at: AT, user: null, outside: false });
  });

  it("reports the connection of the WebSocket, but not that it closes when the page is left", () => {
    const socket = new FakeLiveSocket();
    const win = document.createElement("div");
    const seen = [];
    followConnection(socket, win, (status) => seen.push(status));
    socket.setState("lost");
    socket.setState("open");
    socket.setState("expired");
    assert.deepEqual(seen, [
      { live: false, reason: LOST_REASON },
      { live: true },
      { live: false, reason: LOST_REASON },
    ]);
    win.dispatchEvent(new Event("beforeunload"));
    socket.setState("lost");
    assert.equal(seen.length, 3);
    socket.setState("open");
    assert.deepEqual(seen[3], { live: true });
    // Without a window (tests of the pages) the connection is still reported
    const other = new FakeLiveSocket();
    followConnection(other, null, (status) => seen.push(status));
    other.setState("lost");
    assert.equal(seen.length, 5);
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
