import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { BUSY, autoMount, mount } from "../pages/login.js";

/** The form of registration/login.html. */
function page() {
  document.body.innerHTML = `<form class="card login__card" method="post" action="/accounts/login/">
    <input name="username" value="alice"><input name="password" type="password" value="pw">
    <button class="button login__submit" type="submit"><span class="spinner" aria-hidden="true"></span>Sign in</button>
  </form>`;
  const form = document.querySelector("form");
  // jsdom does not navigate: the submission is only the event
  form.addEventListener("submit", (event) => event.preventDefault());
  return form;
}

function submit(form) {
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
}

function pageshow(win, persisted) {
  const event = new window.Event("pageshow");
  Object.defineProperty(event, "persisted", { value: persisted });
  win.dispatchEvent(event);
}

describe("login page", () => {
  it("mounts on the login form only", () => {
    assert.equal(autoMount({ querySelector: () => null }), null);
    assert.equal(autoMount(undefined), null);
    page();
    assert.equal(autoMount(document).button.textContent, "Sign in");
  });

  it("shows a busy, disabled button while the sign-in is sent", () => {
    const form = page();
    const { button } = mount(form, window);
    assert.equal(button.disabled, false);
    submit(form);
    assert.equal(button.disabled, true);
    assert.ok(button.classList.contains(BUSY));
    assert.equal(button.getAttribute("aria-busy"), "true");
  });

  it("gets the button back when the page is shown from the back/forward cache", () => {
    const form = page();
    const { button } = mount(form, window);
    submit(form);
    pageshow(window, false); // A normal load: the button stays as it is
    assert.equal(button.disabled, true);
    pageshow(window, true);
    assert.equal(button.disabled, false);
    assert.ok(!button.classList.contains(BUSY));
    assert.equal(button.getAttribute("aria-busy"), null);
  });
});
