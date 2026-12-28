import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  ApiError,
  csrfToken,
  getFile,
  getJSON,
  handleAuthError,
  loginRedirect,
  loginUrl,
  postFile,
  sendJSON,
} from "../lib/api.js";
import { CONNECTION_EVENT, connectionState, reportConnection } from "../lib/connection.js";
import { COPY_FEEDBACK_MS, copyButton } from "../lib/clipboard.js";
import {
  alertBox,
  clear,
  errorAlert,
  h,
  icon,
  s,
  setAlert,
  stateBadge,
  updateChildren,
  warningIcon,
} from "../lib/dom.js";
import {
  base58,
  capitalize,
  formatClock,
  formatDateTime,
  formatRate,
  isoTime,
  formatValue,
  hostAddress,
  pad2,
  plural,
  sentenceSubject,
} from "../lib/format.js";
import { findInSearchField, guardUnload, onPageRestore, replaceQuery } from "../lib/page.js";
import { RETRY_INTERVAL, loadPage } from "../lib/retry.js";
import { saveBlob } from "../lib/save_file.js";
import { naturalCompare } from "../lib/sort.js";
import { resetSharedSocket } from "../lib/socket.js";
import {
  EXPIRED_TEXT,
  LOST_TEXT,
  autoMount,
  mount,
  renderConfigDb,
  renderDataDb,
  renderNotice,
  renderRole,
  renderStatus,
} from "../pages/header.js";
import {
  csrfDocument,
  FakeLiveSocket,
  FakeWebSocket,
  fakeFetch,
  fakeHistory,
  fakeLocation,
  jsonResponse,
  tick,
} from "./helpers.js";

describe("api", () => {
  it("reads the CSRF token from the cookie", () => {
    // Only its own: the other ones are of other applications on the host
    const doc = csrfDocument("abc%3D");
    const others = "a=b; csrftoken=other; kraken_00000000_csrftoken=other";
    assert.equal(csrfToken({ ...doc, cookie: `${others}; ${doc.cookie}` }), "abc=");
    assert.equal(csrfToken({ ...doc, cookie: others }), "");
    assert.equal(csrfToken({ ...doc, cookie: "" }), "");
  });

  it("gets JSON", async () => {
    const fetchFn = fakeFetch({ "/x": { a: 1 } });
    assert.deepEqual(await getJSON("/x", { fetchFn }), { a: 1 });
    assert.equal(fetchFn.calls[0].init.headers.Accept, "application/json");
  });

  it("raises ApiError with message and details", async () => {
    const fetchFn = async () => jsonResponse({ error: "Bad", details: [1] }, 422);
    await assert.rejects(
      getJSON("/x", { fetchFn }),
      (err) => err instanceof ApiError && err.status === 422 && err.message === "Bad" && err.details[0] === 1,
    );
  });

  it("raises a generic error for non-JSON or detail-less errors", async () => {
    await assert.rejects(
      getJSON("/x", { fetchFn: async () => jsonResponse("<html>", 500) }),
      (err) => err.message === "Request failed (500)" && err.details === null,
    );
    await assert.rejects(
      getJSON("/x", { fetchFn: async () => jsonResponse({ error: "Nope" }, 403) }),
      (err) => err.details === null,
    );
    await assert.rejects(
      getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 502) }),
      (err) => err.status === 502 && !err.fromApi,
    );
    await assert.rejects(
      getJSON("/x", { fetchFn: async () => jsonResponse({ error: "Down" }, 503) }),
      (err) => err.fromApi,
    );
  });

  it("returns null for 204 and empty bodies", async () => {
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 204) }), null);
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 200) }), null);
  });

  it("sends JSON with the CSRF token", async () => {
    const fetchFn = fakeFetch({ "/x": { ok: true } });
    await sendJSON("/x", "POST", { a: 1 }, { fetchFn, doc: csrfDocument("t") });
    const { init } = fetchFn.calls[0];
    assert.equal(init.method, "POST");
    assert.equal(init.headers["X-CSRFToken"], "t");
    assert.equal(init.headers["Content-Type"], "application/json");
    assert.equal(init.body, '{"a":1}');
    await sendJSON("/x", "DELETE", undefined, { fetchFn, doc: csrfDocument("") });
    assert.equal(fetchFn.calls[1].init.body, undefined);
  });

  it("adds extra headers such as If-Match", async () => {
    const fetchFn = fakeFetch({ "/x": { ok: true } });
    await getJSON("/x", { fetchFn, headers: { "If-None-Match": '"r1"' } });
    assert.equal(fetchFn.calls[0].init.headers["If-None-Match"], '"r1"');
    assert.equal(fetchFn.calls[0].init.headers.Accept, "application/json");
    await sendJSON(
      "/x",
      "PUT",
      {},
      { fetchFn, doc: csrfDocument("t"), headers: { "If-Match": '"r2"', "X-CSRFToken": "forged" } },
    );
    assert.equal(fetchFn.calls[1].init.headers["If-Match"], '"r2"');
    assert.equal(fetchFn.calls[1].init.headers["X-CSRFToken"], "t");
  });

  it("uses the global fetch and document by default", async () => {
    const original = globalThis.fetch;
    globalThis.fetch = fakeFetch({ "/x": { a: 2 } });
    try {
      assert.deepEqual(await getJSON("/x"), { a: 2 });
      assert.deepEqual(await sendJSON("/x", "PUT", {}), { a: 2 });
    } finally {
      globalThis.fetch = original;
    }
  });

  it("redirects to the login page", () => {
    let target = null;
    loginRedirect({ pathname: "/live/", search: "?topic=a", assign: (url) => (target = url) });
    assert.equal(target, "/accounts/login/?next=%2Flive%2F%3Ftopic%3Da");
    assert.equal(loginUrl({ pathname: "/", search: "" }), "/accounts/login/?next=%2F");
  });

  it("redirects to the login page on 401 only", () => {
    const assigned = [];
    const location = { pathname: "/admin/settings/", search: "", assign: (url) => assigned.push(url) };
    assert.equal(handleAuthError(new ApiError("x", 401), location), true);
    assert.equal(handleAuthError(new ApiError("x", 403), location), false);
    assert.equal(handleAuthError(new Error("x"), location), false);
    assert.deepEqual(assigned, ["/accounts/login/?next=%2Fadmin%2Fsettings%2F"]);
  });

  it("sends a user who must change the password to the profile page", () => {
    const assigned = [];
    const location = { pathname: "/live/", search: "", assign: (url) => assigned.push(url) };
    const details = { password_change_url: "/kraken/accounts/profile/" };
    assert.equal(handleAuthError(new ApiError("You must change your password first.", 403, details), location), true);
    // Another refusal, e.g. of the admin settings, is the page's to show
    assert.equal(handleAuthError(new ApiError("x", 403, { other: 1 }), location), false);
    assert.equal(handleAuthError(new ApiError("x", 409, details), location), false);
    assert.deepEqual(assigned, ["/kraken/accounts/profile/"]);
  });

  it("takes the login page from the page, below the sub-path of the web interface", () => {
    const doc = document.implementation.createHTMLDocument("");
    doc.body.dataset.loginUrl = "/kraken/accounts/login/";
    assert.equal(
      loginUrl({ pathname: "/kraken/live/", search: "" }, doc),
      "/kraken/accounts/login/?next=%2Fkraken%2Flive%2F",
    );
    // A document without a body, e.g. while it is parsed
    assert.equal(loginUrl({ pathname: "/", search: "" }, { body: null }), "/accounts/login/?next=%2F");
  });
});

describe("api files", () => {
  it("posts a file unchanged with the CSRF token", async () => {
    const fetchFn = fakeFetch({ "/restore/": { token: "t" } });
    const text = { name: "backup.json.gz", size: 3 };
    const answer = await postFile("/restore/", text, { fetchFn, doc: csrfDocument("secret") });
    assert.deepEqual(answer, { token: "t" });
    const [{ init }] = fetchFn.calls;
    assert.equal(init.method, "POST");
    assert.equal(init.body, text);
    assert.equal(init.headers["X-CSRFToken"], "secret");
    await assert.rejects(postFile("/other/", text, { fetchFn, doc: csrfDocument("") }), ApiError);
  });

  it("gets a file with the name the server gives it", async () => {
    const blob = { size: 2 };
    const file = (disposition) => async () => ({
      ok: true,
      status: 200,
      headers: { get: (name) => (name === "Content-Disposition" ? disposition : null) },
      blob: async () => blob,
    });
    const fetchFn = fakeFetch({
      "/named/": file('attachment; filename="kraken-config-20261221T220509Z.json"'),
      "/plain/": file(null),
      "/down/": () => jsonResponse({ error: "The database is unavailable." }, 503),
    });
    assert.deepEqual(await getFile("/named/", "fallback.json", { fetchFn }), {
      blob,
      filename: "kraken-config-20261221T220509Z.json",
    });
    assert.deepEqual(await getFile("/plain/", "fallback.json", { fetchFn }), { blob, filename: "fallback.json" });
    await assert.rejects(getFile("/down/", "fallback.json", { fetchFn }), { status: 503, fromApi: true });
  });
});

describe("connection", () => {
  it("classifies failed requests", () => {
    assert.equal(connectionState(new TypeError("Failed to fetch")), "lost");
    assert.equal(connectionState(new ApiError("Authentication required.", 401, null, true)), "expired");
    assert.equal(connectionState(new ApiError("Request failed (502)", 502)), "lost");
    assert.equal(connectionState(new ApiError("Request failed (504)", 504)), "lost");
    assert.equal(connectionState(new ApiError("The configuration database is unavailable.", 503, null, true)), "ok");
    assert.equal(connectionState(new ApiError("Request failed (500)", 500)), "ok");
    assert.equal(connectionState(new ApiError("Bad", 422, null, true)), "ok");
  });

  it("reports to the document", () => {
    const seen = [];
    const listener = (event) => seen.push(event.detail.state);
    document.addEventListener(CONNECTION_EVENT, listener);
    try {
      reportConnection("lost");
      const other = h("div");
      other.addEventListener(CONNECTION_EVENT, listener);
      reportConnection("expired", other);
    } finally {
      document.removeEventListener(CONNECTION_EVENT, listener);
    }
    assert.deepEqual(seen, ["lost", "expired"]);
  });
});

describe("dom", () => {
  it("builds elements with attributes, data, styles, events and children", () => {
    let clicked = 0;
    const el = h(
      "a",
      {
        class: ["tag", null, "x"],
        href: "/y",
        dataset: { id: "3" },
        style: { width: "10px" },
        on: { click: () => clicked++ },
        aria: { label: "L" },
        hidden: true,
        skip: false,
        none: null,
      },
      "text",
      [h("b", { class: "b", text: "bold" }), null, [42]],
      false,
      undefined,
    );
    el.dispatchEvent(new Event("click"));
    assert.equal(el.getAttribute("class"), "tag x");
    assert.equal(el.dataset.id, "3");
    assert.equal(el.style.width, "10px");
    assert.equal(el.getAttribute("aria-label"), "L");
    assert.equal(el.getAttribute("hidden"), "");
    assert.equal(el.hasAttribute("skip"), false);
    assert.equal(el.textContent, "textbold42");
    assert.equal(clicked, 1);
    assert.equal(h("i").outerHTML, "<i></i>");
    assert.equal(h("i", null, "x").outerHTML, "<i>x</i>");
  });

  it("builds SVG elements and clears children", () => {
    const svg = s("svg", { viewBox: "0 0 1 1" }, s("path", { d: "M0 0" }));
    assert.equal(svg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.equal(s("g").childNodes.length, 0);
    assert.equal(clear(svg).childNodes.length, 0);
  });

  it("keeps the unchanged children when it updates them", () => {
    const parent = h("div", {}, h("p", {}, "note"), h("table", {}, h("tr", { class: "row" }, "a")));
    const [note, table] = parent.children;
    // Same content: nothing is replaced, so that the row under the mouse keeps its hover state
    updateChildren(parent, [h("p", {}, "note"), h("table", {}, h("tr", { class: "row" }, "a"))]);
    assert.equal(parent.children[0], note);
    assert.equal(parent.children[1], table);
    // Only the changed child is replaced
    updateChildren(parent, [h("p", {}, "new note"), h("table", {}, h("tr", { class: "row" }, "a"))]);
    assert.notEqual(parent.children[0], note);
    assert.equal(parent.children[0].textContent, "new note");
    assert.equal(parent.children[1], table);
    // Another number of children, or text between them: all are replaced
    updateChildren(parent, [h("table", {}, "b")]);
    assert.equal(parent.innerHTML, "<table>b</table>");
    parent.append("text");
    const [replaced] = updateChildren(parent, [h("p"), h("table", {}, "b")]).children;
    assert.equal(parent.innerHTML, "<p></p><table>b</table>");
    assert.equal(replaced.tagName, "P");
  });

  it("renders icons", () => {
    assert.equal(icon("check").getAttribute("aria-hidden"), "true");
    assert.equal(icon("warning", { label: "W" }).getAttribute("aria-label"), "W");
    assert.equal(icon("runtime").getAttribute("class"), "icon icon--runtime");
    // Shapes other than paths: the search magnifier keeps the butt line cap of its handle
    const search = icon("search");
    assert.equal(search.getAttribute("class"), "icon icon--search");
    assert.equal(search.querySelector("circle").hasAttribute("tag"), false);
    assert.equal(search.querySelector("path").getAttribute("stroke-linecap"), "butt");
    assert.throws(() => icon("nope"), /Unknown icon/);
  });

  it("renders state badges and warnings", () => {
    assert.match(stateBadge(true).className, /state-icon--enabled/);
    assert.equal(stateBadge(false).textContent, "No");
    assert.equal(warningIcon("Unassigned").title, "Unassigned");
  });

  it("renders an alert box", () => {
    const note = alertBox("warning", "warning", "Careful");
    assert.equal(note.className, "alert alert--warning");
    assert.equal(note.getAttribute("role"), "note");
    assert.ok(note.querySelector("svg.icon--warning[aria-hidden='true']"));
    assert.equal(note.querySelector("span").textContent, "Careful");
    const status = alertBox("info", "runtime", ["1 ", h("b", {}, "new")], { role: "status", class: "config-x" });
    assert.equal(status.className, "alert alert--info config-x");
    assert.equal(status.getAttribute("role"), "status");
    assert.equal(status.querySelector("span").innerHTML, "1 <b>new</b>");
  });

  it("shows a message in a hidden alert box and hides it again", () => {
    const box = alertBox("error", "warning", null, { role: "alert", hidden: true });
    assert.equal(box.hidden, true);
    setAlert(box, "Bad");
    assert.equal(box.hidden, false);
    assert.equal(box.textContent, "Bad");
    assert.ok(box.querySelector("svg.icon--warning"));
    setAlert(box, null);
    assert.equal(box.hidden, true);
    assert.equal(box.textContent, "");
  });

  it("renders the error alert", () => {
    const alert = errorAlert("Boom");
    assert.equal(alert.className, "alert alert--error");
    assert.equal(alert.getAttribute("role"), "alert");
    assert.ok(alert.querySelector("svg.icon--cross[aria-hidden='true']"));
    assert.equal(alert.querySelector("span").textContent, "Boom");
    assert.equal(alert.textContent, "Boom");
  });
});

describe("format", () => {
  it("pluralizes and capitalizes", () => {
    assert.equal(plural(1, "unsaved change"), "1 unsaved change");
    assert.equal(plural(2, "unsaved change"), "2 unsaved changes");
    assert.equal(plural(0, "conflict"), "0 conflicts");
    assert.equal(capitalize("someone"), "Someone");
    assert.equal(sentenceSubject("someone", ["someone"]), "Someone");
    assert.equal(sentenceSubject("alice", ["someone"]), "alice");
    assert.equal(capitalize(""), "");
  });

  it("encodes Tinkerforge UIDs", () => {
    assert.equal(base58(125633), "Dm6");
    assert.equal(base58(0), "1");
    assert.equal(base58(57), "Z");
    assert.throws(() => base58(-1), RangeError);
  });

  it("joins a host and its port, an IPv6 address in brackets", () => {
    assert.equal(hostAddress("192.168.1.40", 1234), "192.168.1.40:1234");
    assert.equal(hostAddress("bench.lab", "5025"), "bench.lab:5025");
    assert.equal(hostAddress("2001:db8::1", 5025), "[2001:db8::1]:5025");
    assert.equal(hostAddress("[2001:db8::1]", 5025), "[2001:db8::1]:5025");
    // The daemon also takes an IPv4 address as a number
    assert.equal(hostAddress(3232235777, 1234), "3232235777:1234");
  });

  it("formats values", () => {
    assert.equal(formatValue(22.4123456789, "°C"), "22.4123 °C");
    assert.equal(formatValue(9.999870001, "V", 7), "9.99987 V");
    assert.equal(formatValue(null), "–");
    assert.equal(formatValue(undefined), "–");
    assert.equal(formatValue(Number.NaN), "–");
    assert.equal(formatValue("ON"), "ON");
    assert.equal(formatValue(true, "x"), "true x");
  });

  it("formats dates", () => {
    assert.match(formatDateTime("2026-11-28T14:02:00Z"), /^2026-11-2\d \d\d:02$/);
    assert.match(formatDateTime(0), /^19(70|69)-/);
    assert.match(formatDateTime(1700000007.9, { seconds: true }), /^2023-11-1\d \d\d:\d3:27$/);
    assert.equal(formatDateTime(null), "–");
    assert.equal(formatDateTime(undefined), "–");
    assert.equal(formatDateTime(""), "–");
    assert.equal(formatDateTime("garbage"), "–");
  });

  it("gives a Unix timestamp in ISO 8601, unless it is beyond the dates of JavaScript", () => {
    assert.equal(isoTime(1700000007.9), "2023-11-14T22:13:27.900Z");
    assert.equal(isoTime(0), "1970-01-01T00:00:00.000Z");
    assert.equal(isoTime(8.64e12), "+275760-09-13T00:00:00.000Z");
    for (const timestamp of [1e300, -1e300, 8.64e12 + 1, NaN, Infinity]) {
      assert.equal(isoTime(timestamp), null);
    }
  });

  it("formats the time of day", () => {
    const date = new Date(2026, 11, 2, 9, 4, 5);
    assert.equal(pad2(7), "07");
    assert.equal(pad2(12), "12");
    assert.equal(formatClock(date), "09:04:05");
    assert.equal(formatClock(date, { seconds: false }), "09:04");
    assert.equal(formatClock(null), "–");
    assert.equal(formatClock(undefined), "–");
    assert.equal(formatClock(new Date(Number.NaN)), "–");
    assert.equal(formatDateTime(date.getTime() / 1000), "2026-12-02 09:04");
    assert.equal(formatDateTime(date.getTime() / 1000, { seconds: true }), "2026-12-02 09:04:05");
  });

  it("formats rates", () => {
    assert.equal(formatRate(14.2), "14 msg/s");
    assert.equal(formatRate(0.234), "0.23 msg/s");
    assert.equal(formatRate(null), "–");
    assert.equal(formatRate(undefined), "–");
    assert.equal(formatRate(Number.NaN), "–");
  });
});

describe("sort", () => {
  it("compares texts in natural order: numbers by their value, case insensitive, ties by the text", () => {
    const texts = ["lab 10", "Lab 2", "lab 2", "Lab 02", "beta", "Alpha"];
    assert.deepEqual([...texts].sort(naturalCompare), ["Alpha", "beta", "Lab 02", "Lab 2", "lab 2", "lab 10"]);
    assert.deepEqual([...texts].reverse().sort(naturalCompare), [...texts].sort(naturalCompare));
    assert.equal(naturalCompare("West PID 9", "west pid 10"), -1);
    assert.equal(naturalCompare("lab", "Lab"), 1);
    assert.equal(naturalCompare("Lab", "lab"), -1);
    assert.equal(naturalCompare("lab", "lab"), 0);
  });
});

describe("header status", () => {
  const el = () => h("span", { dataset: { status: "mqtt", socketUrl: "/ws/live/" } });
  const loc = { pathname: "/topology/", search: "?id=1" };

  it("shows connected, other states and no connection", () => {
    const dot = el();
    renderStatus(dot, "connected");
    assert.equal(dot.textContent, "MQTT", "only the name");
    assert.equal(dot.title, "MQTT connected");
    assert.equal(dot.getAttribute("aria-label"), "MQTT connected");
    assert.ok(dot.classList.contains("status-dot--ok"));
    renderStatus(dot, "connecting");
    assert.equal(dot.getAttribute("aria-label"), "MQTT connecting");
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.ok(!dot.classList.contains("status-dot--ok"));
  });

  it("shows the state of the sensor data database", () => {
    const dot = h("span");
    renderDataDb(dot, "connected");
    assert.equal(dot.textContent, "PostgreSQL", "only the name");
    assert.equal(dot.getAttribute("aria-label"), "PostgreSQL connected");
    assert.ok(dot.classList.contains("status-dot--ok"));
    assert.equal(dot.title, "PostgreSQL connected");
    renderDataDb(dot, "disconnected", "connection refused");
    assert.equal(dot.getAttribute("aria-label"), "PostgreSQL disconnected");
    assert.equal(dot.title, "PostgreSQL disconnected\nconnection refused");
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.ok(!dot.classList.contains("status-dot--ok"));
    renderDataDb(dot, "read-only", "No privileges.");
    assert.deepEqual([...dot.classList], ["status-dot--warning"], "yellow");
    assert.equal(dot.title, "PostgreSQL read-only\nNo privileges.");
    // Connected, but something optional does not work: yellow; what, only if the server tells (admins)
    renderDataDb(dot, "connected", "No SELECT.", true);
    assert.deepEqual([...dot.classList], ["status-dot--warning"]);
    assert.equal(dot.getAttribute("aria-label"), "PostgreSQL connected (limited)");
    assert.equal(dot.title, "PostgreSQL connected (limited)\nNo SELECT.");
    renderDataDb(dot, "connected", null, true);
    assert.equal(dot.title, "PostgreSQL connected (limited)");
    // The text for users who are no admins
    renderDataDb(dot, "disconnected", null, false, "Down.");
    assert.equal(dot.title, "Down.");
    assert.doesNotMatch(dot.getAttribute("aria-label"), /disconnected/);
    renderConfigDb(dot, "disconnected", null, "Down.");
    assert.equal(dot.title, "Down.");
    renderStatus(dot, "disconnected", "Down.");
    assert.equal(dot.title, "Down.");
    renderDataDb(dot, "unconfigured");
    assert.equal(dot.getAttribute("aria-label"), "PostgreSQL not configured");
    assert.ok(!dot.classList.contains("status-dot--error"), "grey");
    assert.equal(dot.title, "PostgreSQL not configured");
  });

  it("shows the state of the configuration database", () => {
    const dot = h("span");
    renderConfigDb(dot, "connected");
    assert.equal(dot.textContent, "MongoDB", "only the name");
    assert.equal(dot.getAttribute("aria-label"), "MongoDB connected");
    assert.ok(dot.classList.contains("status-dot--ok"));
    assert.equal(dot.title, "MongoDB connected");
    renderConfigDb(dot, "disconnected", "db:27017: [Errno 111] Connection refused");
    assert.equal(dot.getAttribute("aria-label"), "MongoDB disconnected");
    assert.equal(dot.title, "MongoDB disconnected\ndb:27017: [Errno 111] Connection refused");
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.ok(!dot.classList.contains("status-dot--ok"));
    renderConfigDb(dot, "read-only", "Connected to a secondary.");
    assert.equal(dot.getAttribute("aria-label"), "MongoDB read-only");
    assert.equal(dot.title, "MongoDB read-only\nConnected to a secondary.");
    assert.deepEqual([...dot.classList], ["status-dot--warning"], "yellow");
    renderConfigDb(dot, "connecting");
    assert.equal(dot.getAttribute("aria-label"), "MongoDB connecting");
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.ok(!dot.classList.contains("status-dot--warning"));
    assert.equal(dot.title, "MongoDB connecting");
  });

  it("pushes the state of the configuration database and shows the lost connection there too", () => {
    const header = h("header", { class: "site-header" }, h("div", {}, el()));
    const dot = header.querySelector("span");
    const configDb = h("span");
    const socket = new FakeLiveSocket();
    mount(dot, { socket, configDb, doc: h("div"), win: { addEventListener: () => {} }, loc });
    assert.deepEqual(socket.streams, ["status", "configdb"]);
    socket.update("configdb", { state: "connected", connected: true, reason: null });
    assert.equal(configDb.getAttribute("aria-label"), "MongoDB connected");
    socket.setState("lost");
    assert.equal(configDb.getAttribute("aria-label"), "MongoDB unreachable");
    socket.setState("expired");
    assert.equal(configDb.getAttribute("aria-label"), "MongoDB unknown");
  });

  it("pushes the state of the sensor data database and shows the lost connection there too", () => {
    const header = h("header", { class: "site-header" }, h("div", {}, el()));
    const dot = header.querySelector("span");
    const dataDb = h("span");
    const socket = new FakeLiveSocket();
    mount(dot, { socket, dataDb, doc: h("div"), win: { addEventListener: () => {} }, loc });
    assert.deepEqual(socket.streams, ["status", "datadb"]);
    socket.update("datadb", { state: "connected", connected: true, configured: true, reason: null });
    assert.equal(dataDb.getAttribute("aria-label"), "PostgreSQL connected");
    socket.setState("lost");
    assert.equal(dataDb.getAttribute("aria-label"), "PostgreSQL unreachable");
    socket.setState("expired");
    assert.equal(dataDb.getAttribute("aria-label"), "PostgreSQL unknown");
  });

  it("follows the role of the user and the Admin item of the navigation", () => {
    const header = h("header", { class: "site-header" }, h("div", {}, el()));
    const dot = header.querySelector("span");
    const role = h("span", {}, " · editor");
    const nav = h("nav", { dataset: { adminUrl: "/admin/" } }, h("a", { href: "/live/" }, "Live data"));
    const socket = new FakeLiveSocket();
    let reloads = 0;
    const page = { ...loc, reload: () => reloads++ };
    const user = h("a", { class: "site-header__user" }, "alice");
    mount(dot, { socket, role, nav, user, doc: h("div"), win: { addEventListener: () => {} }, loc: page });
    assert.deepEqual(socket.streams, ["status", "profile"]);
    socket.update("profile", { first_name: "", role: "admin" });
    assert.equal(role.textContent, " · admin");
    assert.equal(user.textContent, "alice", "without a username it is left alone");
    // An admin renamed the user
    socket.update("profile", { username: "ally", role: "admin" });
    assert.equal(user.textContent, "ally");
    const item = nav.lastChild;
    assert.equal(
      item.outerHTML,
      '<a class="site-nav__link" href="/admin/" data-nav="admin" data-label="Admin">Admin</a>',
    );
    socket.update("profile", { role: "admin" });
    assert.equal(nav.querySelectorAll("[data-nav='admin']").length, 1, "added once");
    socket.update("profile", { role: "viewer" });
    assert.equal(role.textContent, "", "no role is shown for viewers");
    assert.equal(nav.querySelector("[data-nav='admin']"), null);
    socket.update("profile", {});
    assert.equal(role.textContent, "", "a deleted user changes nothing");
    assert.equal(reloads, 0);
    // On an admin page, an admin who is no longer one reloads it: the server refuses the page then
    nav.append(h("a", { dataset: { nav: "admin" }, aria: { current: "page" } }, "Admin"));
    socket.update("profile", { role: "editor" });
    assert.equal(reloads, 1);
    assert.equal(role.textContent, " · editor");
    // Not a page that goes elsewhere by itself, e.g. the users page after the admin demoted their own account
    nav.ownerDocument.body.dataset.leaving = "true";
    socket.update("profile", { role: "viewer" });
    assert.equal(reloads, 1);
    delete nav.ownerDocument.body.dataset.leaving;
    // Without a navigation only the role is shown
    renderRole(role, null, { role: "admin" });
    assert.equal(role.textContent, " · admin");
    // Without the element of the username only the role
    const other = new FakeLiveSocket();
    const alone = h("span", {}, "");
    mount(el(), { socket: other, role: alone, doc: h("div"), win: { addEventListener: () => {} }, loc: page });
    other.update("profile", { username: "ally", role: "editor" });
    assert.equal(alone.textContent, " · editor");
  });

  it("reloads a page that offers to change the configuration when the user may no longer, or may now", () => {
    const body = document.body;
    const role = h("span", {}, " · editor");
    const page = h("div", { dataset: { canEdit: "true" } });
    body.append(role, page);
    let reloads = 0;
    const location = { ...loc, reload: () => reloads++ };
    // Still an editor, or an admin now: the page fits
    renderRole(role, null, { role: "editor" }, location);
    renderRole(role, null, { role: "admin" }, location);
    assert.equal(reloads, 0);
    // A viewer now: the page still shows "Save" and "Delete", which the server refuses
    renderRole(role, null, { role: "viewer" }, location);
    assert.equal(reloads, 1);
    assert.equal(role.textContent, "");
    renderRole(role, null, { role: "viewer" }, location);
    assert.equal(reloads, 1);
    // An editor again: the read-only page gets its buttons
    renderRole(role, null, { role: "editor" }, location);
    assert.equal(reloads, 2);
    // Other pages show the same to every role
    page.remove();
    renderRole(role, null, { role: "viewer" }, location);
    assert.equal(reloads, 2);
    role.remove();
  });

  it("renders the notice", () => {
    const notice = h("div", { hidden: true });
    renderNotice(notice, "lost", loc);
    assert.equal(notice.hidden, false);
    assert.ok(notice.classList.contains("alert--warning"));
    assert.equal(notice.textContent, LOST_TEXT);
    const icon = notice.firstChild;
    renderNotice(notice, "lost", loc);
    assert.equal(notice.firstChild, icon, "not rebuilt");
    renderNotice(notice, "expired", loc);
    assert.ok(notice.classList.contains("alert--error"));
    assert.ok(!notice.classList.contains("alert--warning"));
    assert.equal(notice.textContent, `${EXPIRED_TEXT} Sign in`);
    assert.equal(notice.querySelector("a").getAttribute("href"), "/accounts/login/?next=%2Ftopology%2F%3Fid%3D1");
    renderNotice(notice, "ok", loc);
    assert.equal(notice.hidden, true);
    assert.equal(notice.childNodes.length, 0);
  });

  function setup() {
    const header = h("header", { class: "site-header" }, h("div", {}, el()));
    const container = h("div", {}, header);
    const dot = header.querySelector("span");
    const doc = h("div");
    const winListeners = {};
    const win = { addEventListener: (type, fn) => (winListeners[type] = fn) };
    const socket = new FakeLiveSocket();
    const watcher = mount(dot, { socket, doc, win, loc });
    const report = (state) => doc.dispatchEvent(new CustomEvent(CONNECTION_EVENT, { detail: { state } }));
    return { container, dot, doc, watcher, socket, report, winListeners };
  }

  it("shows the pushed status and puts the hidden notice below the header", () => {
    const { container, watcher, dot, socket } = setup();
    assert.equal(container.lastChild.className, "connection-notice-dock");
    assert.equal(container.lastChild.firstChild, watcher.notice);
    assert.equal(watcher.notice.hidden, true);
    assert.deepEqual(socket.streams, ["status"]);
    assert.equal(dot.textContent, "", "nothing known before the first update");
    socket.update("status", { connected: true, state: "connected" });
    assert.equal(dot.getAttribute("aria-label"), "MQTT connected");
    socket.update("status", { connected: false, state: "disconnected" });
    assert.equal(dot.getAttribute("aria-label"), "MQTT disconnected");
  });

  it("shows connection lost while the socket is closed and hides it again", () => {
    const { watcher, dot, socket } = setup();
    socket.setState("lost");
    assert.equal(watcher.notice.textContent, LOST_TEXT);
    assert.equal(dot.getAttribute("aria-label"), "MQTT unreachable");
    socket.setState("open");
    assert.equal(watcher.notice.hidden, true);
  });

  it("asks to log in again once the server closes the socket as unauthorized", () => {
    const { watcher, dot, socket } = setup();
    socket.setState("expired");
    assert.match(watcher.notice.textContent, /session has expired/);
    assert.equal(dot.getAttribute("aria-label"), "MQTT unknown");
  });

  it("follows the reports of the pages", () => {
    const { watcher, socket, report } = setup();
    report("ok"); // already ok
    assert.equal(socket.reconnects, 0);
    report("lost"); // the socket tells whether the server is reachable
    assert.equal(socket.reconnects, 1);
    assert.equal(watcher.notice.hidden, true);
    report("expired");
    assert.match(watcher.notice.textContent, /session has expired/);
    report("lost"); // stays expired, e.g. the live data stream gets a 401: no new connection
    assert.match(watcher.notice.textContent, /session has expired/);
    assert.equal(socket.reconnects, 1);
    report("ok"); // e.g. logged in again in another tab: the socket connects again
    assert.equal(watcher.notice.hidden, true);
    assert.equal(socket.reconnects, 2);
  });

  it("reconnects at once when the browser goes online and when the tab is shown or focused", () => {
    const { socket, winListeners, doc } = setup();
    winListeners.online();
    winListeners.focus();
    assert.equal(socket.reconnects, 2);
    doc.visibilityState = "hidden";
    doc.dispatchEvent(new Event("visibilitychange"));
    assert.equal(socket.reconnects, 2, "not while hidden");
    doc.visibilityState = "visible";
    doc.dispatchEvent(new Event("visibilitychange"));
    assert.equal(socket.reconnects, 3);
  });

  it("ignores the closed socket when the page is left", () => {
    const { watcher, socket, winListeners, dot } = setup();
    socket.update("status", { connected: true, state: "connected" });
    winListeners.beforeunload();
    socket.setState("lost");
    assert.equal(watcher.notice.hidden, true);
    assert.equal(dot.getAttribute("aria-label"), "MQTT connected", "the status keeps its state");
    assert.equal(dot.classList.contains("status-dot--ok"), true);
  });

  it("mounts after the status element without a header", () => {
    const dot = el();
    const parent = h("div", {}, dot);
    const watcher = mount(dot, { socket: new FakeLiveSocket(), doc: h("div"), win: h("div"), loc });
    assert.equal(parent.lastChild.firstChild, watcher.notice);
  });

  it("watches the connection without the states of the services", () => {
    // A user who must change the password gets the status part of the header without its dots
    const status = h("div", { class: "site-header__status", dataset: { socketUrl: "/ws/live/" } });
    h("header", { class: "site-header" }, status);
    const socket = new FakeLiveSocket();
    const watcher = mount(status, { socket, mqtt: null, doc: h("div"), win: h("div"), loc });
    socket.setState("lost");
    assert.equal(watcher.notice.hidden, false);
    assert.equal(status.childElementCount, 0, "no dot is added");
    assert.deepEqual([...socket.handlers.keys()], []);
  });

  it("shows the hidden dots of a user who changed the password with the first states", () => {
    // A user who must change the password gets the dots hidden and empty
    const mqtt = h("span", { dataset: { status: "mqtt" }, hidden: true });
    const configDb = h("span", { dataset: { status: "configdb" }, hidden: true });
    const dataDb = h("span", { dataset: { status: "datadb" }, hidden: true });
    const status = h("div", { class: "site-header__status" }, mqtt, configDb, dataDb);
    h("header", { class: "site-header" }, status);
    const socket = new FakeLiveSocket();
    mount(status, { socket, mqtt, configDb, dataDb, doc: h("div"), win: h("div"), loc });
    socket.setState("lost");
    assert.deepEqual([mqtt.hidden, configDb.hidden, dataDb.hidden], [true, true, true], "no state to lose");
    assert.equal(mqtt.getAttribute("aria-label"), null);
    // The new connection after the password change sends the states
    socket.setState("open");
    socket.update("status", { connected: true, state: "connected" });
    socket.update("configdb", { state: "connected", reason: null });
    socket.update("datadb", { state: "connected", reason: null });
    assert.deepEqual([mqtt.hidden, configDb.hidden, dataDb.hidden], [false, false, false]);
    assert.equal(mqtt.getAttribute("aria-label"), "MQTT connected");
  });

  it("follows a sensor data database that becomes limited and is no longer", () => {
    const dataDb = h("span", { dataset: { status: "datadb" } });
    const status = h("div", { class: "site-header__status" }, dataDb);
    h("header", { class: "site-header" }, status);
    const socket = new FakeLiveSocket();
    mount(status, { socket, dataDb, doc: h("div"), win: h("div"), loc });
    const connected = { state: "connected", connected: true, configured: true, reason: null, limited: false };
    const seen = [];
    for (const update of [connected, { ...connected, reason: "No SELECT.", limited: true }, connected]) {
      socket.update("datadb", update);
      seen.push([dataDb.title, [...dataDb.classList].join(" ")]);
    }
    assert.deepEqual(seen, [
      ["PostgreSQL connected", "status-dot--ok"],
      ["PostgreSQL connected (limited)\nNo SELECT.", "status-dot--warning"],
      ["PostgreSQL connected", "status-dot--ok"],
    ]);
  });

  it("mounts automatically only when the header is present, with the shared socket", () => {
    assert.equal(autoMount({ querySelector: () => null }), null);
    assert.equal(autoMount(undefined), null);
    const original = globalThis.WebSocket;
    globalThis.WebSocket = FakeWebSocket;
    try {
      const dot = el();
      const configDb = h("span", { dataset: { status: "configdb" } });
      const dataDb = h("span", { dataset: { status: "datadb" } });
      h("div", {}, dot, configDb, dataDb);
      const role = h("span", { dataset: { headerRole: "" } });
      const nav = h("nav", { class: "site-nav" });
      const elements = {
        "[data-status='mqtt']": dot,
        "[data-status='configdb']": configDb,
        "[data-status='datadb']": dataDb,
        "[data-header-role]": role,
        ".site-nav": nav,
      };
      const watcher = autoMount({ querySelector: (selector) => elements[selector] ?? dot });
      assert.ok(watcher.notice);
      const socket = FakeWebSocket.instances.at(-1);
      assert.equal(socket.url, "ws://localhost/ws/live/");
      socket.open();
      // The subscriptions made before the socket was open are sent together
      assert.deepEqual(socket.messages, [{ type: "subscribe", streams: ["status", "configdb", "datadb", "profile"] }]);
    } finally {
      resetSharedSocket();
      globalThis.WebSocket = original;
    }
  });
});

describe("copy button", () => {
  function timers() {
    const pending = new Map();
    let next = 0;
    return {
      pending,
      setTimeoutFn: (fn, ms) => {
        pending.set(++next, { fn, ms });
        return next;
      },
      clearTimeoutFn: (id) => pending.delete(id),
    };
  }

  it("copies the text and shows a check mark for a moment", async () => {
    const written = [];
    const t = timers();
    const button = copyButton("abc", {
      label: "Copy UUID",
      clipboard: { writeText: async (text) => written.push(text) },
      ...t,
    });
    assert.equal(button.type, "button");
    assert.equal(button.title, "Copy UUID");
    assert.equal(button.getAttribute("aria-label"), "Copy UUID");
    assert.ok(button.querySelector(".icon--copy"));

    button.click();
    await tick();
    assert.deepEqual(written, ["abc"]);
    assert.equal(button.title, "Copied");
    assert.equal(button.getAttribute("aria-label"), "Copied");
    assert.ok(button.querySelector(".icon--check"));
    assert.equal(button.classList.contains("copy-button--failed"), false);

    // A second click restarts the timer
    button.click();
    await tick();
    assert.equal(t.pending.size, 1);
    const [{ fn, ms }] = t.pending.values();
    assert.equal(ms, COPY_FEEDBACK_MS);
    fn();
    assert.equal(button.title, "Copy UUID");
    assert.ok(button.querySelector(".icon--copy"));
  });

  it("shows a cross if the browser refused", async () => {
    const doc = globalThis.document;
    const execCommand = doc.execCommand;
    doc.execCommand = () => false;
    try {
      const button = copyButton("abc", { clipboard: undefined, ...timers() });
      assert.equal(button.title, "Copy");
      button.click();
      await tick();
      assert.equal(button.title, "Copy failed");
      assert.ok(button.querySelector(".icon--cross"));
      assert.ok(button.classList.contains("copy-button--failed"));
    } finally {
      doc.execCommand = execCommand;
    }
  });

  it("uses the global timers by default", async () => {
    const { setTimeout: setTimeoutFn, clearTimeout: clearTimeoutFn } = globalThis;
    const t = timers();
    Object.assign(globalThis, { setTimeout: t.setTimeoutFn, clearTimeout: t.clearTimeoutFn });
    let button;
    try {
      button = copyButton("abc", { clipboard: { writeText: async () => {} } });
    } finally {
      Object.assign(globalThis, { setTimeout: setTimeoutFn, clearTimeout: clearTimeoutFn });
    }
    button.click();
    await tick();
    assert.equal(button.title, "Copied");
    const [reset] = t.pending.values();
    reset.fn();
    assert.equal(button.title, "Copy");
  });
});

describe("page", () => {
  const pageshow = (persisted) => Object.assign(new Event("pageshow"), { persisted });

  it("calls back when the page is restored from the back/forward cache", () => {
    const win = new globalThis.window.EventTarget();
    let calls = 0;
    onPageRestore(() => calls++, win);
    win.dispatchEvent(pageshow(false)); // A normal load
    assert.equal(calls, 0);
    win.dispatchEvent(pageshow(true));
    assert.equal(calls, 1);
  });

  it("listens on the window by default", () => {
    let calls = 0;
    onPageRestore(() => calls++);
    globalThis.window.dispatchEvent(pageshow(true));
    assert.equal(calls, 1);
  });

  it("points Ctrl+F to the search field once, then to the browser's search", () => {
    document.body.replaceChildren();
    const input = h("input", { type: "search", value: "lab" });
    const other = h("input", {});
    document.body.append(other, input);
    const remove = findInSearchField(input);
    const press = (init) => {
      const event = new KeyboardEvent("keydown", { key: "f", bubbles: true, cancelable: true, ...init });
      document.activeElement.dispatchEvent(event);
      return event.defaultPrevented;
    };
    other.focus();
    // Not the search shortcut: left alone
    assert.equal(press({ key: "g", ctrlKey: true }), false);
    assert.equal(press({}), false);
    assert.equal(press({ ctrlKey: true, shiftKey: true }), false);
    assert.equal(press({ ctrlKey: true, altKey: true }), false);
    assert.equal(document.activeElement, other);
    // First press: the search field, with its text selected
    assert.equal(press({ ctrlKey: true }), true);
    assert.equal(document.activeElement, input);
    assert.deepEqual([input.selectionStart, input.selectionEnd], [0, 3]);
    // Second press: the browser's search
    assert.equal(press({ ctrlKey: true }), false);
    // Cmd+F on macOS, also with Caps Lock
    other.focus();
    assert.equal(press({ metaKey: true, key: "F" }), true);
    // A field that cannot take the focus leaves the browser's search
    other.focus();
    input.disabled = true;
    assert.equal(press({ ctrlKey: true }), false);
    assert.equal(document.activeElement, other);
    input.disabled = false;
    remove();
    assert.equal(press({ ctrlKey: true }), false);
    document.body.replaceChildren();
  });

  it("asks before leaving with unsaved changes", () => {
    let changes = false;
    const handlers = [];
    const handler = guardUnload({ addEventListener: (name, fn) => handlers.push([name, fn]) }, () => changes);
    assert.equal(handlers[0][0], "beforeunload");
    const event = {
      prevented: false,
      returnValue: undefined,
      preventDefault() {
        this.prevented = true;
      },
    };
    handler(event);
    assert.equal(event.prevented, false);
    changes = true;
    handler(event);
    assert.equal(event.prevented, true);
    assert.equal(event.returnValue, "");
    assert.equal(typeof guardUnload(undefined, () => false), "function");
  });

  it("replaces parameters of the query string without a new history entry", () => {
    const location = fakeLocation("/live/");
    const history = fakeHistory(location);
    replaceQuery({ topic: ["a/b", "c"], window: "60" }, { location, history });
    assert.equal(location.search, "?topic=a%2Fb&topic=c&window=60");
    // Other parameters are kept, a changed one moves to the end
    replaceQuery({ topic: "d" }, { location, history });
    assert.equal(location.search, "?window=60&topic=d");
    replaceQuery({ window: null, missing: null }, { location, history });
    assert.deepEqual(history.urls, [
      "/live/?topic=a%2Fb&topic=c&window=60",
      "/live/?window=60&topic=d",
      "/live/?topic=d",
    ]);
    // Without parameters: the plain path
    replaceQuery({ topic: [] }, { location, history });
    assert.equal(history.urls.at(-1), "/live/");
    assert.equal(location.search, "");
  });
});

describe("loadPage", () => {
  /** A page that loads with the answers of `results` (an error fails the attempt); the retries run at once. */
  function page(results) {
    const root = h("div", {}, "Loading …");
    document.body.append(root);
    const seen = [];
    const listener = (event) => seen.push(event.detail.state);
    document.addEventListener(CONNECTION_EVENT, listener);
    const location = { pathname: "/config/hosts/", search: "", assign: (url) => (location.assigned = url) };
    const delays = [];
    const loaded = loadPage(
      async () => {
        const result = results.shift();
        if (result instanceof Error) {
          throw result;
        }
        return result;
      },
      {
        root,
        subject: "configuration",
        doc: document,
        location,
        setTimeoutFn: (resolve, delay) => (delays.push(delay), resolve()),
      },
    );
    const done = async () => {
      const result = await loaded;
      document.removeEventListener(CONNECTION_EVENT, listener);
      root.remove();
      return result;
    };
    return { root, seen, location, delays, done };
  }
  const UNAVAILABLE = new ApiError("The configuration database is unavailable.", 503, null, true);

  it("returns what was loaded", async () => {
    const { root, seen, delays, done } = page(["data"]);
    assert.equal(await done(), "data");
    assert.deepEqual([root.textContent, seen, delays], ["Loading …", [], []]);
  });

  it("shows why the page is not loaded and tries again", async () => {
    const { root, seen, location, delays, done } = page([UNAVAILABLE, new TypeError("Failed to fetch"), "data"]);
    const texts = [];
    const observer = new window.MutationObserver(() => texts.push(root.querySelector(".alert--error").textContent));
    observer.observe(root, { childList: true });
    assert.equal(await done(), "data");
    observer.disconnect();
    assert.deepEqual(texts, [
      "The configuration database is unavailable. The configuration is shown again as soon as the " +
        "database is reachable.",
      "The connection to the server is lost. The configuration is shown again as soon as the server is reachable.",
    ]);
    assert.deepEqual(seen, ["ok", "lost"]);
    assert.deepEqual(delays, [RETRY_INTERVAL, RETRY_INTERVAL]);
    assert.equal(location.assigned, undefined);
  });

  it("gives up on an error a retry cannot fix", async () => {
    const { root, seen, delays, done } = page([new ApiError("Unknown collection", 404, null, true)]);
    assert.equal(await done(), undefined);
    assert.equal(
      root.querySelector(".alert--error").textContent,
      "Could not load the configuration: Unknown collection",
    );
    assert.deepEqual([seen, delays], [["ok"], []]);
  });

  it("goes to the login page if the session expired, but only on the first attempt", async () => {
    const first = page([new ApiError("Not signed in", 401, null, true)]);
    assert.equal(await first.done(), undefined);
    assert.equal(first.location.assigned, "/accounts/login/?next=%2Fconfig%2Fhosts%2F");
    assert.deepEqual([first.root.textContent, first.seen], ["Loading …", []]);

    // Later the header asks to log in again, and the page keeps its message
    const later = page([UNAVAILABLE, new ApiError("Not signed in", 401, null, true)]);
    assert.equal(await later.done(), undefined);
    assert.equal(later.location.assigned, undefined);
    assert.deepEqual(later.seen, ["ok", "expired"]);
    assert.match(later.root.textContent, /^The configuration database is unavailable\./);
  });

  it("gives up when the page is gone", async () => {
    const { root, delays, done } = page([UNAVAILABLE, "data"]);
    root.remove();
    assert.equal(await done(), undefined);
    assert.deepEqual(delays, [RETRY_INTERVAL]);
  });
});

describe("saveBlob", () => {
  it("saves a blob through a temporary link and keeps its URL until the download has started", () => {
    const blob = {};
    const revoked = [];
    const timeouts = [];
    const urlApi = {
      createObjectURL: (data) => (assert.equal(data, blob), "blob:1"),
      revokeObjectURL: (url) => revoked.push(url),
    };
    let clicked = null;
    const onClick = (event) => {
      clicked = { href: event.target.getAttribute("href"), name: event.target.getAttribute("download") };
      event.preventDefault();
    };
    document.body.addEventListener("click", onClick);
    saveBlob(blob, "backup.json", { urlApi, setTimeoutFn: (fn) => timeouts.push(fn) });
    document.body.removeEventListener("click", onClick);
    assert.deepEqual(clicked, { href: "blob:1", name: "backup.json" });
    assert.equal(document.querySelector("a[download]"), null);
    assert.deepEqual(revoked, []);
    timeouts.forEach((fn) => fn());
    assert.deepEqual(revoked, ["blob:1"]);
  });
});
