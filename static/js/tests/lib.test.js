import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ApiError, csrfToken, getJSON, loginRedirect, sendJSON } from "../lib/api.js";
import { clear, h, icon, s, stateBadge, warningIcon } from "../lib/dom.js";
import { base58, formatDateTime, formatRate, formatValue } from "../lib/format.js";
import { POLL_INTERVAL, autoMount, mount, updateStatus } from "../pages/header.js";
import { fakeFetch, jsonResponse, tick } from "./helpers.js";

describe("api", () => {
  it("reads the CSRF token from the cookie", () => {
    assert.equal(csrfToken({ cookie: "a=b; csrftoken=abc%3D" }), "abc=");
    assert.equal(csrfToken({ cookie: "" }), "");
  });

  it("gets JSON", async () => {
    const fetchFn = fakeFetch({ "/x": { a: 1 } });
    assert.deepEqual(await getJSON("/x", { fetchFn }), { a: 1 });
    assert.equal(fetchFn.calls[0].init.headers.Accept, "application/json");
  });

  it("raises ApiError with message and details", async () => {
    const fetchFn = async () => jsonResponse({ error: "Bad", details: [1] }, 422);
    await assert.rejects(getJSON("/x", { fetchFn }), (err) => err instanceof ApiError && err.status === 422 && err.message === "Bad" && err.details[0] === 1);
  });

  it("raises a generic error for non-JSON or detail-less errors", async () => {
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse("<html>", 500) }), (err) => err.message === "Request failed (500)" && err.details === null);
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse({ error: "Nope" }, 403) }), (err) => err.details === null);
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 502) }), (err) => err.status === 502);
  });

  it("returns null for 204 and empty bodies", async () => {
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 204) }), null);
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 200) }), null);
  });

  it("sends JSON with the CSRF token", async () => {
    const fetchFn = fakeFetch({ "/x": { ok: true } });
    await sendJSON("/x", "POST", { a: 1 }, { fetchFn, doc: { cookie: "csrftoken=t" } });
    const { init } = fetchFn.calls[0];
    assert.equal(init.method, "POST");
    assert.equal(init.headers["X-CSRFToken"], "t");
    assert.equal(init.headers["Content-Type"], "application/json");
    assert.equal(init.body, '{"a":1}');
    await sendJSON("/x", "DELETE", undefined, { fetchFn, doc: { cookie: "" } });
    assert.equal(fetchFn.calls[1].init.body, undefined);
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
  });
});

describe("dom", () => {
  it("builds elements with attributes, data, styles, events and children", () => {
    let clicked = 0;
    const el = h(
      "a",
      { class: ["tag", null, "x"], href: "/y", dataset: { id: "3" }, style: { width: "10px" }, on: { click: () => clicked++ }, aria: { label: "L" }, hidden: true, skip: false, none: null },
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

  it("renders icons", () => {
    assert.equal(icon("check").getAttribute("aria-hidden"), "true");
    assert.equal(icon("warning", { label: "W" }).getAttribute("aria-label"), "W");
    assert.equal(icon("warning").querySelectorAll("path").length, 2);
    assert.equal(icon("runtime").querySelectorAll("path").length, 2);
    assert.throws(() => icon("nope"), /Unknown icon/);
  });

  it("renders state badges and warnings", () => {
    assert.match(stateBadge(true).className, /state-icon--enabled/);
    assert.equal(stateBadge(false).textContent, "No");
    assert.equal(warningIcon("Unassigned").title, "Unassigned");
  });
});

describe("format", () => {
  it("encodes Tinkerforge UIDs", () => {
    assert.equal(base58(125633), "Dm6");
    assert.equal(base58(0), "1");
    assert.equal(base58(57), "Z");
    assert.throws(() => base58(-1), RangeError);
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
    assert.equal(formatDateTime(null), "–");
    assert.equal(formatDateTime(undefined), "–");
    assert.equal(formatDateTime(""), "–");
    assert.equal(formatDateTime("garbage"), "–");
  });

  it("formats rates", () => {
    assert.equal(formatRate(14.2), "14 msg/s");
    assert.equal(formatRate(0.234), "0.23 msg/s");
    assert.equal(formatRate(null), "–");
    assert.equal(formatRate(undefined), "–");
    assert.equal(formatRate(Number.NaN), "–");
  });
});

describe("header status", () => {
  const el = () => h("span", { dataset: { status: "mqtt", statusUrl: "/s" } });

  it("shows connected, other states and errors", async () => {
    const dot = el();
    assert.equal(await updateStatus(dot, { fetchFn: fakeFetch({ "/s": { connected: true, state: "connected" } }) }), "connected");
    assert.equal(dot.textContent, "MQTT connected");
    assert.ok(dot.classList.contains("status-dot--ok"));
    assert.equal(await updateStatus(dot, { fetchFn: fakeFetch({ "/s": { connected: false, state: "connecting" } }) }), "connecting");
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.equal(await updateStatus(dot, { fetchFn: async () => jsonResponse({}, 500) }), "unreachable");
  });

  it("polls periodically", async () => {
    const dot = el();
    let callback = null;
    let delay = null;
    const id = mount(dot, { fetchFn: fakeFetch({ "/s": { connected: true } }), setIntervalFn: (fn, ms) => ((callback = fn), (delay = ms), 7) });
    assert.equal(id, 7);
    assert.equal(delay, POLL_INTERVAL);
    callback();
    await tick();
    assert.equal(dot.textContent, "MQTT connected");
  });

  it("mounts automatically only when the header is present", () => {
    assert.equal(autoMount({ querySelector: () => null }), null);
    assert.equal(autoMount(undefined), null);
    const originalFetch = globalThis.fetch;
    const originalInterval = globalThis.setInterval;
    globalThis.fetch = fakeFetch({ "/s": { connected: true } });
    globalThis.setInterval = () => 9;
    try {
      assert.equal(autoMount({ querySelector: () => el() }), 9);
    } finally {
      globalThis.fetch = originalFetch;
      globalThis.setInterval = originalInterval;
    }
  });
});
