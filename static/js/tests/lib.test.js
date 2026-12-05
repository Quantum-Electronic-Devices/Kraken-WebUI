import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ApiError, csrfToken, getJSON, loginRedirect, loginUrl, sendJSON } from "../lib/api.js";
import { CONNECTION_EVENT, connectionState, reportConnection } from "../lib/connection.js";
import { COPY_FEEDBACK_MS, copyButton } from "../lib/clipboard.js";
import { clear, h, icon, s, stateBadge, warningIcon } from "../lib/dom.js";
import { base58, formatDateTime, formatRate, formatValue } from "../lib/format.js";
import { onPageRestore } from "../lib/page.js";
import { EXPIRED_TEXT, LOST_TEXT, POLL_INTERVAL, RETRY_INTERVAL, autoMount, mount, renderNotice, updateStatus } from "../pages/header.js";
import { fakeFetch, jsonResponse, tick } from "./helpers.js";

describe("api", () => {
  it("reads the CSRF token from the cookie", () => {
    assert.equal(csrfToken({ cookie: "a=b; csrftoken=other; kraken_csrftoken=abc%3D" }), "abc=");
    assert.equal(csrfToken({ cookie: "csrftoken=other" }), "");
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
    await assert.rejects(
      getJSON("/x", { fetchFn: async () => jsonResponse("<html>", 500) }),
      (err) => err.message === "Request failed (500)" && err.details === null,
    );
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse({ error: "Nope" }, 403) }), (err) => err.details === null);
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 502) }), (err) => err.status === 502 && !err.fromApi);
    await assert.rejects(getJSON("/x", { fetchFn: async () => jsonResponse({ error: "Down" }, 503) }), (err) => err.fromApi);
  });

  it("returns null for 204 and empty bodies", async () => {
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 204) }), null);
    assert.equal(await getJSON("/x", { fetchFn: async () => jsonResponse(undefined, 200) }), null);
  });

  it("sends JSON with the CSRF token", async () => {
    const fetchFn = fakeFetch({ "/x": { ok: true } });
    await sendJSON("/x", "POST", { a: 1 }, { fetchFn, doc: { cookie: "kraken_csrftoken=t" } });
    const { init } = fetchFn.calls[0];
    assert.equal(init.method, "POST");
    assert.equal(init.headers["X-CSRFToken"], "t");
    assert.equal(init.headers["Content-Type"], "application/json");
    assert.equal(init.body, '{"a":1}');
    await sendJSON("/x", "DELETE", undefined, { fetchFn, doc: { cookie: "" } });
    assert.equal(fetchFn.calls[1].init.body, undefined);
  });

  it("adds extra headers such as If-Match", async () => {
    const fetchFn = fakeFetch({ "/x": { ok: true } });
    await getJSON("/x", { fetchFn, headers: { "If-None-Match": '"r1"' } });
    assert.equal(fetchFn.calls[0].init.headers["If-None-Match"], '"r1"');
    assert.equal(fetchFn.calls[0].init.headers.Accept, "application/json");
    await sendJSON("/x", "PUT", {}, { fetchFn, doc: { cookie: "kraken_csrftoken=t" }, headers: { "If-Match": '"r2"', "X-CSRFToken": "forged" } });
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

  it("renders icons", () => {
    assert.equal(icon("check").getAttribute("aria-hidden"), "true");
    assert.equal(icon("warning", { label: "W" }).getAttribute("aria-label"), "W");
    assert.equal(icon("warning").querySelectorAll("path").length, 2);
    assert.equal(icon("runtime").querySelectorAll("path").length, 2);
    assert.equal(icon("copy").querySelectorAll("path").length, 2);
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
    assert.match(formatDateTime(1700000007.9, { seconds: true }), /^2023-11-1\d \d\d:\d3:27$/);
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
  const loc = { pathname: "/topology/", search: "?id=1" };

  it("shows connected, other states and errors", async () => {
    const dot = el();
    assert.deepEqual(await updateStatus(dot, { fetchFn: fakeFetch({ "/s": { connected: true, state: "connected" } }) }), {
      state: "connected",
      connection: "ok",
    });
    assert.equal(dot.textContent, "MQTT connected");
    assert.ok(dot.classList.contains("status-dot--ok"));
    assert.deepEqual(await updateStatus(dot, { fetchFn: fakeFetch({ "/s": { connected: false, state: "connecting" } }) }), {
      state: "connecting",
      connection: "ok",
    });
    assert.ok(dot.classList.contains("status-dot--error"));
    assert.deepEqual(await updateStatus(dot, { fetchFn: async () => jsonResponse({}, 500) }), { state: "unreachable", connection: "ok" });
    assert.deepEqual(await updateStatus(dot, { fetchFn: async () => Promise.reject(new TypeError("Failed to fetch")) }), {
      state: "unreachable",
      connection: "lost",
    });
    assert.deepEqual(await updateStatus(dot, { fetchFn: async () => jsonResponse({ error: "Authentication required." }, 401) }), {
      state: "unknown",
      connection: "expired",
    });
    assert.equal(dot.textContent, "MQTT unknown");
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
    assert.equal(notice.textContent, `${EXPIRED_TEXT} Log in`);
    assert.equal(notice.querySelector("a").getAttribute("href"), "/accounts/login/?next=%2Ftopology%2F%3Fid%3D1");
    renderNotice(notice, "ok", loc);
    assert.equal(notice.hidden, true);
    assert.equal(notice.childNodes.length, 0);
  });

  function setup(route) {
    const header = h("header", { class: "site-header" }, h("div", {}, el()));
    const container = h("div", {}, header);
    const dot = header.querySelector("span");
    const doc = h("div");
    const winListeners = {};
    const win = { addEventListener: (type, fn) => (winListeners[type] = fn) };
    const timers = [];
    const cleared = [];
    const response = { current: route };
    const fetchFn = async () => response.current();
    const watcher = mount(dot, {
      fetchFn,
      setTimeoutFn: (fn, ms) => (timers.push({ fn, ms }), timers.length),
      clearTimeoutFn: (id) => cleared.push(id),
      doc,
      win,
      loc,
    });
    const last = () => timers.at(-1);
    const fire = async () => {
      await last().fn();
    };
    const report = (state) => doc.dispatchEvent(new CustomEvent(CONNECTION_EVENT, { detail: { state } }));
    return { container, dot, doc, watcher, timers, cleared, last, fire, report, response, winListeners };
  }

  const ok = () => jsonResponse({ connected: true });
  const down = () => Promise.reject(new TypeError("Failed to fetch"));
  const expired = () => jsonResponse({ error: "Authentication required." }, 401);

  it("polls periodically and puts the hidden notice below the header", async () => {
    const { container, watcher, last, fire, dot } = setup(ok);
    await watcher.ready;
    assert.equal(container.lastChild.className, "connection-notice-dock");
    assert.equal(container.lastChild.firstChild, watcher.notice);
    assert.equal(watcher.notice.hidden, true);
    assert.equal(last().ms, POLL_INTERVAL);
    await fire();
    assert.equal(dot.textContent, "MQTT connected");
    assert.equal(last().ms, POLL_INTERVAL);
  });

  it("shows connection lost, retries faster and hides it again", async () => {
    const { watcher, last, fire, response } = setup(down);
    await watcher.ready;
    assert.equal(watcher.notice.textContent, LOST_TEXT);
    assert.equal(last().ms, RETRY_INTERVAL);
    await fire();
    assert.equal(last().ms, RETRY_INTERVAL);
    response.current = ok;
    await fire();
    assert.equal(watcher.notice.hidden, true);
    assert.equal(last().ms, POLL_INTERVAL);
  });

  it("asks to log in again once the server answers 401 and stops polling", async () => {
    const { watcher, timers, fire, response } = setup(down);
    await watcher.ready;
    response.current = expired;
    await fire();
    assert.match(watcher.notice.textContent, /session has expired/);
    assert.equal(watcher.timer, null);
    const count = timers.length;
    await watcher.check();
    assert.equal(timers.length, count);
  });

  it("follows the reports of the pages", async () => {
    const { watcher, timers, last, report, response, cleared } = setup(ok);
    await watcher.ready;
    const count = timers.length;
    report("ok"); // already ok: polling continues unchanged
    assert.equal(timers.length, count);
    response.current = down;
    report("lost"); // checked right away
    assert.equal(last().ms, 0);
    assert.equal(watcher.notice.hidden, true);
    await last().fn();
    assert.equal(watcher.notice.textContent, LOST_TEXT);
    report("ok"); // e.g. the live stream is open again
    assert.equal(watcher.notice.hidden, true);
    assert.equal(last().ms, POLL_INTERVAL);
    report("expired");
    assert.match(watcher.notice.textContent, /session has expired/);
    assert.equal(watcher.timer, null);
    assert.ok(cleared.length > 0);
    const after = timers.length;
    report("lost"); // stays expired
    assert.equal(timers.length, after);
    assert.match(watcher.notice.textContent, /session has expired/);
  });

  it("checks at once when the browser goes on- or offline and when the tab is shown or focused", async () => {
    const { watcher, winListeners, response, doc } = setup(ok);
    await watcher.ready;
    for (const type of ["offline", "online", "focus"]) {
      response.current = type === "online" ? ok : down;
      await winListeners[type]();
      assert.equal(watcher.notice.hidden, type === "online", type);
    }
    response.current = ok;
    doc.visibilityState = "hidden";
    doc.dispatchEvent(new Event("visibilitychange"));
    await tick();
    assert.equal(watcher.notice.hidden, false, "not checked while hidden");
    doc.visibilityState = "visible";
    doc.dispatchEvent(new Event("visibilitychange"));
    await tick();
    assert.equal(watcher.notice.hidden, true);
  });

  it("ignores aborted requests when the page is left", async () => {
    const { watcher, winListeners } = setup(down);
    winListeners.beforeunload();
    await watcher.ready;
    assert.equal(watcher.notice.hidden, true);
  });

  it("mounts after the status element without a header", async () => {
    const dot = el();
    const parent = h("div", {}, dot);
    const watcher = mount(dot, { fetchFn: ok, setTimeoutFn: () => 1, clearTimeoutFn: () => {}, doc: h("div"), win: h("div"), loc });
    await watcher.ready;
    assert.equal(parent.lastChild.firstChild, watcher.notice);
  });

  it("mounts automatically only when the header is present", async () => {
    assert.equal(autoMount({ querySelector: () => null }), null);
    assert.equal(autoMount(undefined), null);
    const originalFetch = globalThis.fetch;
    const originalTimeout = globalThis.setTimeout;
    globalThis.fetch = fakeFetch({ "/s": { connected: true } });
    globalThis.setTimeout = () => 9;
    try {
      const dot = el();
      h("div", {}, dot);
      const watcher = autoMount({ querySelector: () => dot });
      await watcher.ready;
      assert.equal(watcher.timer, 9);
    } finally {
      globalThis.fetch = originalFetch;
      globalThis.setTimeout = originalTimeout;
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
    const button = copyButton("abc", { label: "Copy UUID", clipboard: { writeText: async (text) => written.push(text) }, ...t });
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
    const button = copyButton("abc", { clipboard: { writeText: async () => {} } });
    button.click();
    await tick();
    assert.equal(button.title, "Copied");
    await new Promise((resolve) => setTimeout(resolve, COPY_FEEDBACK_MS + 50));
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
});
