import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { SolverPool } from "../login/solver_pool.js";
import { BUSY, autoMount, mount } from "../pages/login.js";

/** The form of registration/login.html; `run` answers the sign-in. */
function page(run, options = {}) {
  document.body.innerHTML = `<form class="card login__card" method="post" action="/accounts/login/"
      data-params-url="/accounts/login/params/" data-solver-url="/static/js/login/solver.js"
      data-module-url="/static/vendor/hashwx/hashwx.wasm">
    <div class="alert">Old error</div>
    <input name="username" value="alice"><input name="password" type="password" value="pw">
    <button class="button login__submit" type="submit"><span class="spinner" aria-hidden="true"></span>Sign in</button>
  </form>`;
  const form = document.querySelector("form");
  const native = [];
  form.submit = () => native.push(true); // jsdom does not navigate
  const opened = [];
  const mounted = mount(form, { win: window, run, open: (url) => opened.push(url), ...options });
  return { form, native, opened, ...mounted, password: form.querySelector("[name=password]") };
}

const alerts = () => Array.from(document.querySelectorAll(".alert"), (alert) => alert.textContent);

describe("login page", () => {
  it("mounts on the login form only", () => {
    assert.equal(autoMount({ querySelector: () => null }), null);
    assert.equal(autoMount(undefined), null);
    page();
    assert.equal(autoMount(document).button.textContent, "Sign in");
  });

  it("sends the form with the script and opens the page of the answer", async () => {
    let call;
    const { form, button, opened } = page(async (fields, options) => {
      call = { fields: Object.fromEntries(fields), options };
      return { redirect: "/live/" };
    });
    const event = new window.Event("submit", { cancelable: true });
    form.dispatchEvent(event);
    assert.ok(event.defaultPrevented);
    assert.deepEqual(alerts(), []); // The old error is gone at once
    assert.equal(button.disabled, true);
    assert.ok(button.classList.contains(BUSY));
    assert.equal(button.getAttribute("aria-busy"), "true");
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(opened, ["/live/"]);
    assert.equal(button.disabled, true); // Until the page is loaded
    assert.deepEqual(call.fields, { username: "alice", password: "pw" });
    assert.equal(call.options.url, "http://localhost/accounts/login/");
    assert.equal(call.options.paramsUrl, "/accounts/login/params/");
  });

  it("shows the error and asks for the password again", async () => {
    const { submit, button, password } = page(async () => ({ error: "Wrong." }));
    await submit();
    await submit();
    assert.deepEqual(alerts(), ["Wrong."]);
    assert.equal(button.disabled, false);
    assert.equal(button.getAttribute("aria-busy"), null);
    assert.equal(password.value, "");
    assert.equal(document.activeElement, password);
  });

  it("shows the progress of a puzzle", async () => {
    const seen = [];
    const { submit, form } = page(async (fields, { onProgress }) => {
      const box = form.querySelector(".login__puzzle");
      for (const tried of [0, 1000, 4000]) {
        onProgress({ effort: 1000, tried, rate: 400 });
        assert.equal(box.hidden, false);
        assert.match(box.textContent, /about 3 s/);
        seen.push(box.querySelector("progress").value);
      }
      onProgress(null);
      assert.equal(box.hidden, true);
      return { error: "Wrong." };
    });
    await submit();
    assert.equal(seen[0], 0);
    assert.ok(seen[0] < seen[1] && seen[1] < seen[2] && seen[2] < 1);
  });

  it("lets the browser send the form if the script cannot", async () => {
    const { submit, native, form } = page(async (fields, { onProgress }) => {
      onProgress({ effort: 16, tried: 0, rate: 400 });
      throw new Error("No worker");
    });
    await submit();
    assert.deepEqual(native, [true]);
    assert.ok(form.querySelector(".login__puzzle").hidden);
  });

  it("solves with the worker and the WebAssembly module of the page", async (t) => {
    const urls = [];
    t.mock.method(SolverPool, "create", async (...args) => urls.push(...args));
    const { submit } = page(async (fields, { createSolver }) => {
      await createSolver();
      return { redirect: "/" };
    });
    await submit();
    assert.deepEqual(urls, ["/static/js/login/solver.js", "/static/vendor/hashwx/hashwx.wasm"]);
  });

  it("opens the next page in the window", async () => {
    const assigned = [];
    const win = {
      FormData: window.FormData,
      location: { assign: (url) => assigned.push(url) },
      addEventListener: () => {},
    };
    await page(async () => ({ redirect: "/live/" }), { win, open: undefined }).submit();
    assert.deepEqual(assigned, ["/live/"]);
  });

  it("gets the button back when the page is shown from the back/forward cache", async () => {
    const { submit, button } = page(async () => ({ redirect: "/" }));
    await submit();
    for (const persisted of [false, true]) {
      const event = new window.Event("pageshow");
      Object.defineProperty(event, "persisted", { value: persisted });
      window.dispatchEvent(event);
      assert.equal(button.disabled, !persisted);
    }
    assert.ok(!button.classList.contains(BUSY));
  });
});
