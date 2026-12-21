import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import {
  LiveSocket,
  RECONNECT_MAX,
  RECONNECT_MIN,
  UNAUTHORIZED,
  resetSharedSocket,
  sharedSocket,
  socketUrl,
} from "../lib/socket.js";
import { FakeWebSocket } from "./helpers.js";

// The ids (UUIDs) of the users: of the connection, of the page and another one
const USER_ID = "6b1f0c2e-3d4a-4b5c-8e6f-7a8b9c0d1e26";
const PAGE_USER_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c11";
const OTHER_USER_ID = "2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e22";

function setup() {
  FakeWebSocket.instances.length = 0;
  const timers = [];
  const cleared = [];
  const live = new LiveSocket("ws://h/ws/live/", {
    WebSocketClass: FakeWebSocket,
    // Called as plain functions: the browser's timers throw "Illegal invocation" when called as methods of another
    // object
    setTimeoutFn: function (fn, ms) {
      assert.equal(this, undefined);
      timers.push({ fn, ms });
      return timers.length;
    },
    clearTimeoutFn: function (id) {
      assert.equal(this, undefined);
      cleared.push(id);
    },
  });
  const states = [];
  live.onState((state) => states.push(state));
  const current = () => FakeWebSocket.instances.at(-1);
  return { live, timers, cleared, states, current };
}

describe("live socket", () => {
  afterEach(() => resetSharedSocket());

  it("builds the ws: or wss: URL of a path", () => {
    assert.equal(socketUrl("/ws/live/", { href: "http://kraken.lab:8000/topology/" }), "ws://kraken.lab:8000/ws/live/");
    assert.equal(
      socketUrl("/ws/live/", { href: "https://kraken.example.com/live/" }),
      "wss://kraken.example.com/ws/live/",
    );
    assert.equal(socketUrl("/ws/live/"), "ws://localhost/ws/live/");
  });

  it("connects on the first subscription and subscribes to every stream once it is open", () => {
    const { live, states, current } = setup();
    assert.equal(FakeWebSocket.instances.length, 0, "not before a subscription");
    const updates = [];
    live.subscribe("status", (data) => updates.push(["a", data]));
    live.subscribe("devices", (data) => updates.push(["b", data]));
    assert.equal(FakeWebSocket.instances.length, 1);
    const socket = current();
    assert.equal(socket.url, "ws://h/ws/live/");
    assert.deepEqual(socket.messages, [], "nothing is sent before the socket is open");
    socket.open();
    assert.deepEqual(states, ["open"]);
    assert.deepEqual(socket.messages, [{ type: "subscribe", streams: ["status", "devices"] }]);
    socket.push({ type: "update", stream: "status", data: { connected: true } });
    socket.push({ type: "update", stream: "devices", data: { nodes: [] } });
    assert.deepEqual(updates, [
      ["a", { connected: true }],
      ["b", { nodes: [] }],
    ]);
    // A stream subscribed while open is subscribed at once
    live.subscribe("channels", () => {});
    assert.deepEqual(socket.messages.at(-1), { type: "subscribe", streams: ["channels"] });
  });

  it("follows event streams with their params, again after a reconnect, without replaying events", () => {
    const { live, timers, current } = setup();
    const events = [];
    const stop = live.listen("data", (event, data) => events.push([event, data]), { topics: ["a/#"] });
    assert.equal(FakeWebSocket.instances.length, 1, "listening connects");
    current().open();
    assert.deepEqual(current().messages, [{ type: "subscribe", streams: ["data"], topics: ["a/#"] }]);
    current().push({ type: "event", stream: "data", event: "data", data: [1] });
    current().push({ type: "event", stream: "other", event: "data", data: [2] }); // not followed
    // Listening again replaces the handler and the params
    const again = live.listen("data", (event, data) => events.push(["again", event, data]), { topics: ["b"] });
    assert.deepEqual(current().messages.at(-1), { type: "subscribe", streams: ["data"], topics: ["b"] });
    current().push({ type: "event", stream: "data", event: "overflow", data: { dropped: 1 } });
    stop(); // replaced already: no unsubscribe
    assert.equal(current().messages.length, 2);
    live.listen("config-changes", (event) => events.push([event]));
    assert.deepEqual(current().messages.at(-1), { type: "subscribe", streams: ["config-changes"] });
    current().serverClose();
    timers.at(-1).fn();
    current().open();
    assert.deepEqual(current().messages, [
      { type: "subscribe", streams: ["data"], topics: ["b"] },
      { type: "subscribe", streams: ["config-changes"] },
    ]);
    current().push({ type: "event", stream: "config-changes", event: "reset", data: {} });
    again();
    assert.deepEqual(current().messages.at(-1), { type: "unsubscribe", streams: ["data"] });
    current().push({ type: "event", stream: "data", event: "data", data: [3] });
    assert.deepEqual(events, [["data", [1]], ["again", "overflow", { dropped: 1 }], ["reset"]]);
  });

  it("removes a state listener", () => {
    const { live, current } = setup();
    const seen = [];
    const remove = live.onState((state) => seen.push(state));
    live.subscribe("status", () => {});
    current().open();
    remove();
    current().serverClose();
    assert.deepEqual(seen, ["open"]);
  });

  it("shares a stream between subscribers and unsubscribes when the last one is gone", () => {
    const { live, current } = setup();
    const first = [];
    const second = [];
    const stopFirst = live.subscribe("status", (data) => first.push(data));
    const socket = current();
    socket.open();
    socket.push({ type: "update", stream: "status", data: 1 });
    // A later subscriber gets the last update at once, the server is not asked again
    const stopSecond = live.subscribe("status", (data) => second.push(data));
    assert.deepEqual(second, [1]);
    // ...unless nothing has arrived yet
    live.subscribe("devices", () => {});
    const late = [];
    live.subscribe("devices", (data) => late.push(data));
    assert.deepEqual(late, []);
    assert.equal(socket.messages.filter((message) => message.streams.includes("status")).length, 1);
    socket.push({ type: "update", stream: "status", data: 2 });
    assert.deepEqual(first, [1, 2]);
    assert.deepEqual(second, [1, 2]);
    stopFirst();
    assert.notDeepEqual(socket.messages.at(-1), { type: "unsubscribe", streams: ["status"] });
    stopSecond();
    assert.deepEqual(socket.messages.at(-1), { type: "unsubscribe", streams: ["status"] });
    stopSecond(); // twice: a no-op
    assert.equal(socket.messages.filter((message) => message.type === "unsubscribe").length, 1);
    // Subscribing again asks the server again and does not get the old update
    const again = [];
    live.subscribe("status", (data) => again.push(data));
    assert.deepEqual(again, []);
    assert.deepEqual(socket.messages.at(-1), { type: "subscribe", streams: ["status"] });
  });

  it("ignores invalid messages, errors and updates of other streams", () => {
    const { live, current } = setup();
    const updates = [];
    live.subscribe("status", (data) => updates.push(data));
    const socket = current();
    socket.open();
    socket.push("not json");
    socket.push("null");
    socket.push({ type: "error", message: "Unknown stream", stream: "status" });
    socket.push({ type: "update", stream: "devices", data: {} });
    assert.deepEqual(updates, []);
  });

  it("reconnects with backoff, subscribes again and takes the fresh state", () => {
    const { live, timers, states, current } = setup();
    const updates = [];
    live.subscribe("status", (data) => updates.push(data));
    current().open();
    current().push({ type: "update", stream: "status", data: "old" });
    current().serverClose(1012); // e.g. the server restarts
    assert.deepEqual(states, ["open", "lost"]);
    assert.equal(timers.at(-1).ms, RECONNECT_MIN);
    // A subscriber added meanwhile does not get the old state
    const late = [];
    live.subscribe("status", (data) => late.push(data));
    assert.deepEqual(late, []);
    timers.at(-1).fn();
    current().serverClose(); // the server is still down
    assert.equal(timers.at(-1).ms, 2 * RECONNECT_MIN);
    for (let i = 0; i < 5; i += 1) {
      timers.at(-1).fn();
      current().serverClose();
    }
    assert.equal(timers.at(-1).ms, RECONNECT_MAX);
    timers.at(-1).fn();
    const socket = current();
    socket.open();
    assert.deepEqual(socket.messages, [{ type: "subscribe", streams: ["status"] }]);
    socket.push({ type: "update", stream: "status", data: "new" });
    assert.deepEqual(updates, ["old", "new"]);
    assert.deepEqual(late, ["new"]);
    // The backoff starts over after a successful connection
    socket.serverClose();
    assert.equal(timers.at(-1).ms, RECONNECT_MIN);
  });

  it("stops at an unauthorized close and tries again only when asked", () => {
    const { live, timers, states, current } = setup();
    live.subscribe("status", () => {});
    current().open();
    current().serverClose(UNAUTHORIZED);
    assert.deepEqual(states, ["open", "expired"]);
    assert.equal(timers.length, 0, "no reconnect");
    live.reconnect(); // e.g. logged in again in another tab
    assert.equal(FakeWebSocket.instances.length, 2);
  });

  it("reconnects at once when asked, unless open or connecting", () => {
    const { live, timers, cleared, current } = setup();
    live.reconnect(); // nothing subscribed yet: connects anyway
    assert.equal(FakeWebSocket.instances.length, 1);
    live.reconnect(); // connecting
    current().open();
    live.reconnect(); // open
    assert.equal(FakeWebSocket.instances.length, 1);
    current().serverClose();
    live.reconnect(); // lost: at once, without waiting for the timer
    assert.equal(FakeWebSocket.instances.length, 2);
    assert.ok(cleared.includes(timers.length));
    current().open();
    assert.deepEqual(current().messages, [], "nothing to subscribe");
  });

  it("renews the connection at once, dropping the old one quietly", () => {
    const { live, states, current } = setup();
    live.renew(); // no connection yet
    assert.equal(FakeWebSocket.instances.length, 1);
    live.subscribe("status", () => {});
    const old = current();
    old.open();
    live.renew(); // e.g. a new session key: the server closes the old connection
    assert.equal(FakeWebSocket.instances.length, 2);
    assert.ok(old.closed);
    old.serverClose(UNAUTHORIZED);
    current().open();
    assert.deepEqual(states, ["open", "open"], "the old connection is not reported as expired");
    assert.deepEqual(current().messages, [{ type: "subscribe", streams: ["status"] }]);
    live.close();
    live.renew(); // closed for good
    assert.equal(FakeWebSocket.instances.length, 2);
  });

  it("closes for good", () => {
    const { live, states, current, timers } = setup();
    live.subscribe("status", () => {});
    const socket = current();
    socket.open();
    live.close();
    assert.ok(socket.closed);
    socket.serverClose(1000); // the close event of a socket closed on purpose
    assert.deepEqual(states, ["open"]);
    assert.equal(timers.length, 0);
    live.reconnect();
    assert.equal(FakeWebSocket.instances.length, 1);
    // Closed before it ever connected: it never connects
    const unused = new LiveSocket("ws://h/ws/live/", { WebSocketClass: FakeWebSocket });
    unused.close();
    unused.subscribe("status", () => {});
    assert.equal(FakeWebSocket.instances.length, 1);
  });

  it("keeps the page when the connection is of the user of the page", () => {
    FakeWebSocket.instances.length = 0;
    const changes = [];
    const live = new LiveSocket("ws://h/ws/live/", {
      WebSocketClass: FakeWebSocket,
      user: USER_ID,
      onUserChange: () => changes.push("reload"),
    });
    const updates = [];
    live.subscribe("profile", (data) => updates.push(data));
    const socket = FakeWebSocket.instances.at(-1);
    socket.open();
    socket.push({ type: "hello", user: USER_ID }); // e.g. logged in again as the same user in another tab
    socket.push({ type: "update", stream: "profile", data: { name: "alice" } });
    assert.deepEqual(changes, []);
    assert.deepEqual(updates, [{ name: "alice" }]);
    assert.equal(live.state, "open");
  });

  it("takes the offset of the server clock from the hello and the data events", () => {
    FakeWebSocket.instances.length = 0;
    const clock = { ms: 1_800_000_000_000 };
    const live = new LiveSocket("ws://h/ws/live/", { WebSocketClass: FakeWebSocket, now: () => clock.ms });
    assert.equal(live.clockOffset, 0);
    const events = [];
    live.listen("data", (event, data) => events.push([event, data]));
    const socket = FakeWebSocket.instances.at(-1);
    socket.open();
    socket.push({ type: "hello", user: USER_ID, time: 1_800_000_090 });
    assert.equal(live.clockOffset, 90);
    clock.ms += 1000;
    socket.push({ type: "event", stream: "data", event: "data", data: [], time: 1_800_000_090.5 });
    assert.equal(live.clockOffset, 89.5);
    assert.deepEqual(events, [["data", []]]);
    socket.push({ type: "event", stream: "data", event: "overflow", data: { dropped: 1 } });
    socket.push({ type: "hello", user: USER_ID, time: "soon" });
    socket.push(null);
    assert.equal(live.clockOffset, 89.5, "kept without a time");
  });

  it("measures the offset against the clock of the browser by default", () => {
    const { live, current } = setup();
    live.subscribe("status", () => {});
    current().open();
    current().push({ type: "hello", user: USER_ID, time: Date.now() / 1000 + 60 });
    assert.ok(Math.abs(live.clockOffset - 60) < 5);
  });

  it("reloads the page, showing nothing of the other user, when the connection is of another user", () => {
    FakeWebSocket.instances.length = 0;
    const changes = [];
    const live = new LiveSocket("ws://h/ws/live/", {
      WebSocketClass: FakeWebSocket,
      user: PAGE_USER_ID,
      onUserChange: () => changes.push(live.state),
    });
    const updates = [];
    live.subscribe("profile", (data) => updates.push(data));
    const socket = FakeWebSocket.instances.at(-1);
    socket.open();
    socket.push({ type: "hello", user: USER_ID }); // logged out and in as another user in another tab
    socket.push({ type: "update", stream: "profile", data: { name: "alice" } });
    assert.deepEqual(changes, ["closed"], "closed before the reload");
    assert.deepEqual(updates, [], "the data of the other user is not shown");
    assert.ok(socket.closed);
    live.reconnect();
    assert.equal(FakeWebSocket.instances.length, 1, "no reconnect");
  });

  it("accepts any user without the user of the page", () => {
    FakeWebSocket.instances.length = 0;
    const live = new LiveSocket("ws://h/ws/live/", { WebSocketClass: FakeWebSocket });
    live.subscribe("status", () => {});
    const socket = FakeWebSocket.instances.at(-1);
    socket.open();
    socket.push({ type: "hello", user: USER_ID });
    assert.equal(live.state, "open");
  });

  it("reloads the page by default when the user changed", () => {
    FakeWebSocket.instances.length = 0;
    const location = globalThis.location;
    const reloads = [];
    globalThis.location = { reload: () => reloads.push(true) };
    try {
      const live = new LiveSocket("ws://h/ws/live/", { WebSocketClass: FakeWebSocket, user: PAGE_USER_ID });
      live.subscribe("status", () => {});
      FakeWebSocket.instances.at(-1).open();
      FakeWebSocket.instances.at(-1).push({ type: "hello", user: OTHER_USER_ID });
    } finally {
      globalThis.location = location;
    }
    assert.deepEqual(reloads, [true]);
  });

  it("is shared by the page, from the URL and the user of the header", () => {
    const doc = {
      querySelector: (selector) =>
        selector === "[data-socket-url]" ? { dataset: { socketUrl: "/ws/live/", user: USER_ID } } : null,
    };
    const options = { WebSocketClass: FakeWebSocket, loc: { href: "https://k.example.com/live/" } };
    const live = sharedSocket(doc, options);
    assert.equal(live.url, "wss://k.example.com/ws/live/");
    assert.equal(live.user, USER_ID);
    assert.equal(sharedSocket(), live);
    resetSharedSocket();
    const anyUser = sharedSocket({ querySelector: () => ({ dataset: { socketUrl: "/ws/live/" } }) }, options);
    assert.equal(anyUser.user, null);
    resetSharedSocket();
    assert.equal(sharedSocket({ querySelector: () => null }), null);
    assert.equal(sharedSocket(undefined), null);
    resetSharedSocket(); // nothing to close
  });
});
