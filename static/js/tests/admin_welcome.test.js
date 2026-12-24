import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { WELCOME_HINT, WELCOME_NO_ADDRESS, WELCOME_NO_MAIL, createPanel } from "../admin/users.js";
import { copyButton } from "../lib/clipboard.js";
import {
  HIDE_PASSWORD,
  PASSWORD_ALPHABET,
  PASSWORD_LENGTH,
  SHOW_PASSWORD,
  generatePassword,
  passwordBox,
} from "../lib/password.js";
import { mount } from "../pages/admin_users.js";
import { USERS_URL, data } from "./admin_fixtures.js";
import { api, deps, page } from "./admin_users_helpers.js";
import { click, fakeLocation, jsonResponse, tick, type } from "./helpers.js";

/** A stand-in for crypto.getRandomValues that hands out `bytes` in turn, and throws once they are used up. */
function fakeRandom(bytes) {
  const queue = [...bytes];
  return (array) => {
    for (let index = 0; index < array.length; index += 1) {
      if (!queue.length) {
        throw new Error("no more random bytes");
      }
      array[index] = queue.shift();
    }
    return array;
  };
}

/** Whether a password passes the password validators of the server that do not depend on the user. */
const passesValidators = (password) => password.length >= 8 && !/^\d+$/.test(password);

describe("generated passwords", () => {
  it("are long, from the unambiguous alphabet, with upper- and lower-case letters and digits", () => {
    const seen = new Set();
    for (let index = 0; index < 200; index += 1) {
      const password = generatePassword();
      assert.equal(password.length, PASSWORD_LENGTH);
      assert.ok(
        [...password].every((char) => PASSWORD_ALPHABET.includes(char)),
        password,
      );
      assert.match(password, /[A-Z]/);
      assert.match(password, /[a-z]/);
      assert.match(password, /[0-9]/);
      assert.ok(passesValidators(password), password);
      seen.add(password);
    }
    assert.equal(seen.size, 200);
    for (const char of "0O1lIo") {
      assert.equal(PASSWORD_ALPHABET.includes(char), false, char);
    }
  });

  it("skips the bytes that would favour some characters and draws again without all kinds", () => {
    const alphabet = "Ab3";
    // Bytes from 255 (3 * 85) on are skipped: "AAA", then "AAAA" without all kinds is drawn again, then "Ab3A"
    const getRandomValues = fakeRandom([255, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 0]);
    assert.equal(generatePassword({ length: 4, alphabet, getRandomValues }), "Ab3A");
  });
});

describe("password box", () => {
  it("shows and hides the password with the eye button inside the box", () => {
    const input = document.createElement("input");
    input.type = "password";
    const box = passwordBox(input);
    const { button } = box;
    assert.equal(box.el.className, "password-box");
    assert.deepEqual([...box.el.children], [input, button]);
    assert.ok(input.classList.contains("password-box__input"));
    // A focusable toggle button with a fixed accessible name; the tooltip tells what a click does
    assert.equal(button.tagName, "BUTTON");
    assert.equal(button.type, "button");
    assert.equal(button.getAttribute("aria-label"), SHOW_PASSWORD);
    assert.equal(button.getAttribute("aria-pressed"), "false");
    assert.equal(button.title, SHOW_PASSWORD);
    assert.ok(button.querySelector("svg.icon--eye"));
    click(button);
    assert.equal(input.type, "text");
    assert.equal(button.getAttribute("aria-label"), SHOW_PASSWORD);
    assert.equal(button.getAttribute("aria-pressed"), "true");
    assert.equal(button.title, HIDE_PASSWORD);
    assert.ok(button.querySelector("svg.icon--eye-off"));
    assert.equal(button.querySelector("svg.icon--eye"), null);
    click(button);
    assert.equal(input.type, "password");
    assert.equal(button.getAttribute("aria-pressed"), "false");
    assert.ok(button.querySelector("svg.icon--eye"));
    box.setVisible(true);
    assert.equal(input.type, "text");
    assert.equal(button.getAttribute("aria-pressed"), "true");
  });

  it("starts pressed for a shown password", () => {
    const input = document.createElement("input");
    input.type = "text";
    assert.equal(passwordBox(input).button.getAttribute("aria-pressed"), "true");
  });
});

describe("copy button with a function", () => {
  it("copies the text of the moment", async () => {
    const written = [];
    let text = "first";
    const button = copyButton(() => text, {
      clipboard: { writeText: async (value) => written.push(value) },
      setTimeoutFn: () => 1,
      clearTimeoutFn: () => {},
    });
    text = "second";
    click(button);
    await tick();
    assert.deepEqual(written, ["second"]);
  });
});

describe("new user panel", () => {
  it("generates, shows, hides and copies the initial password", async () => {
    const written = [];
    const panel = createPanel({
      onCreate: async () => null,
      generate: () => "Generated-Pass-42",
      clipboard: { writeText: async (value) => written.push(value) },
    });
    const { password } = panel.inputs;
    const { show, copy, generate } = panel.buttons;
    assert.equal(password.type, "password");
    assert.equal(copy.hidden, true); // Nothing to copy yet
    assert.equal(panel.el.querySelector("label[for=new-user-password]").textContent, "Initial password");
    click(generate);
    assert.equal(password.value, "Generated-Pass-42");
    // Generating does not show the password
    assert.equal(password.type, "password");
    assert.equal(show.getAttribute("aria-pressed"), "false");
    // Copy and the eye button are inside the box of the input, generate beside it: the row does not change when the
    // copy button shows up
    const box = password.parentElement;
    assert.ok(box.classList.contains("password-box"));
    assert.deepEqual([...box.children], [password, copy, show]);
    assert.deepEqual([...box.parentElement.children], [box, generate]);
    assert.equal(copy.hidden, false);
    click(copy);
    await tick();
    assert.deepEqual(written, ["Generated-Pass-42"]);
    click(show);
    assert.equal(password.type, "text");
    assert.equal(show.getAttribute("aria-pressed"), "true");
    // Generating again while it is shown keeps it shown
    click(generate);
    assert.equal(password.type, "text");
    click(show);
    assert.equal(password.type, "password");
    assert.equal(show.getAttribute("aria-pressed"), "false");
    click(show);
    assert.equal(password.type, "text");
    type(password, "");
    assert.equal(copy.hidden, true);
    type(password, "typed-by-carol");
    assert.equal(copy.hidden, false);
    await panel.submit();
    assert.equal(password.value, "");
    assert.equal(password.type, "password");
    assert.equal(show.getAttribute("aria-pressed"), "false");
    assert.equal(copy.hidden, true);
  });

  it("generates with crypto.getRandomValues by default", () => {
    const panel = createPanel({ onCreate: async () => null });
    click(panel.buttons.generate);
    assert.equal(panel.inputs.password.value.length, PASSWORD_LENGTH);
  });

  it("offers no welcome email while emails cannot be sent", () => {
    const panel = createPanel({ onCreate: async () => null });
    const { email, sendWelcome, includePassword } = panel.inputs;
    type(email, "bob@example.com");
    assert.equal(sendWelcome.disabled, true);
    assert.equal(sendWelcome.checked, false);
    assert.equal(includePassword.disabled, true);
    assert.equal(panel.welcomeHint.textContent, WELCOME_NO_MAIL);
  });

  it("chooses the welcome email once an address is entered; the password only if checked", async () => {
    const sent = [];
    let answer = null;
    const panel = createPanel({ onCreate: async (value) => (sent.push(value), answer), mailConfigured: true });
    // A click only changes a checkbox in the document
    document.body.replaceChildren(panel.el);
    const { username, email, password, sendWelcome, includePassword } = panel.inputs;
    assert.equal(sendWelcome.disabled, true);
    assert.equal(sendWelcome.checked, false);
    assert.equal(includePassword.disabled, true);
    assert.equal(panel.welcomeHint.textContent, WELCOME_NO_ADDRESS);
    type(email, "  ");
    assert.equal(sendWelcome.disabled, true);
    type(email, "bob@example.com");
    assert.equal(sendWelcome.disabled, false);
    assert.equal(sendWelcome.checked, true);
    assert.equal(includePassword.disabled, false);
    assert.equal(includePassword.checked, false);
    assert.equal(panel.welcomeHint.textContent, WELCOME_HINT);
    includePassword.checked = true;
    // Unchecked, the password goes with it, and stays unchecked for another address
    sendWelcome.click();
    assert.equal(sendWelcome.checked, false);
    assert.equal(includePassword.disabled, true);
    assert.equal(includePassword.checked, false);
    type(email, "");
    type(email, "bob@example.org");
    assert.equal(sendWelcome.checked, false);
    sendWelcome.click();
    assert.equal(sendWelcome.checked, true);
    includePassword.checked = true;
    username.value = "bob";
    password.value = "Bob-pass-4711!";
    answer = { send_welcome: ["Enter an email address to send a welcome email."] };
    await panel.submit();
    assert.deepEqual(sent.at(-1), {
      username: "bob",
      first_name: "",
      last_name: "",
      email: "bob@example.org",
      role: "viewer",
      password: "Bob-pass-4711!",
      send_welcome: true,
      include_password: true,
    });
    const error = panel.el.querySelector('[data-error-of="send_welcome"]');
    assert.equal(error.hidden, false);
    assert.equal(error.textContent, "Enter an email address to send a welcome email.");
    answer = null;
    await panel.submit();
    assert.equal(error.hidden, true);
    // Created: the choices are forgotten
    assert.equal(sendWelcome.disabled, true);
    assert.equal(sendWelcome.checked, false);
    assert.equal(includePassword.checked, false);
    type(email, "dave@example.com");
    assert.equal(sendWelcome.checked, true);
    assert.equal(includePassword.checked, false);
  });

  it("shows that the welcome email is being sent, then its result, until the next submit", async () => {
    const panel = createPanel({ onCreate: async () => null, mailConfigured: true });
    let done = panel.welcomePending("Sending the welcome email to bob@example.com…");
    const pending = panel.welcomeNote.querySelector(".admin-welcome-pending");
    assert.equal(pending.getAttribute("role"), "status");
    assert.equal(pending.textContent, "Sending the welcome email to bob@example.com…");
    done({ sent: true, message: "Sent a welcome email to bob@example.com." });
    assert.equal(panel.welcomeNote.querySelector(".admin-welcome-pending"), null);
    assert.equal(
      panel.welcomeNote.querySelector(".admin-created").textContent,
      "Sent a welcome email to bob@example.com.",
    );
    done = panel.welcomePending("Sending …");
    done({ sent: false, message: "The welcome email could not be sent." });
    const alert = panel.welcomeNote.querySelector(".alert--warning");
    assert.equal(alert.getAttribute("role"), "alert");
    assert.equal(alert.textContent, "The welcome email could not be sent.");
    // A new submit clears it, and a late result of an earlier email is not shown
    done = panel.welcomePending("Sending …");
    await panel.submit();
    assert.equal(panel.welcomeNote.children.length, 0);
    done({ sent: true, message: "Sent a welcome email to bob@example.com." });
    assert.equal(panel.welcomeNote.children.length, 0);
  });
});

/** A response that arrives when `answer(response)` is called. */
function later() {
  let answer;
  const promise = new Promise((resolve) => (answer = resolve));
  return { response: () => promise, answer };
}

describe("users page with the welcome email", () => {
  const WELCOME_URL = `${USERS_URL}${data().created.id}/welcome/`;

  it("shows the user as created at once, then whether the welcome email was sent", async () => {
    const root = page();
    root.dataset.mailConfigured = "true";
    const created = { ...data().created, email: "erin@lab.example" };
    const email = later();
    const fetchFn = api({ [`POST ${USERS_URL}`]: jsonResponse(created, 201), [`POST ${WELCOME_URL}`]: email.response });
    const state = await mount(root, deps(fetchFn));
    const { panel } = state;
    const { username, email: address, password, includePassword } = panel.inputs;
    username.value = "erin";
    type(address, "erin@lab.example");
    password.value = "Erin-pass-4711!";
    includePassword.checked = true;
    assert.equal(await panel.submit(), null);
    // Created, while the email is still on its way
    assert.equal(panel.status.textContent, "Created erin.");
    assert.equal(panel.welcomeNote.textContent, "Sending the welcome email to erin@lab.example…");
    assert.ok(state.users.some((user) => user.username === "erin"));
    const [create, welcome] = fetchFn.calls.filter((call) => call.method === "POST");
    assert.deepEqual(create.body, {
      username: "erin",
      first_name: "",
      last_name: "",
      email: "erin@lab.example",
      role: "viewer",
      password: "Erin-pass-4711!",
    });
    assert.deepEqual(welcome, {
      method: "POST",
      url: WELCOME_URL,
      body: { include_password: true, password: "Erin-pass-4711!" },
      ifMatch: undefined,
    });
    // Not busy meanwhile: the users that arrive are shown
    assert.equal(state.requests.busy, 0);
    email.answer(jsonResponse({ sent: true, message: "Sent a welcome email to erin@lab.example." }));
    await state.requests.welcome;
    assert.equal(panel.status.textContent, "Created erin.");
    assert.equal(panel.welcomeNote.textContent, "Sent a welcome email to erin@lab.example.");
  });

  it("asks for the email without the password unless it is included, and shows a refusal as a warning", async () => {
    const root = page();
    root.dataset.mailConfigured = "true";
    const fetchFn = api({
      [`POST ${USERS_URL}`]: jsonResponse({ ...data().created, email: "erin@lab.example" }, 201),
      [`POST ${WELCOME_URL}`]: jsonResponse({ error: "The welcome email is invalid." }, 422),
    });
    const state = await mount(root, deps(fetchFn));
    assert.equal(await state.requests.create({ username: "erin", password: "pw", send_welcome: true }), null);
    await state.requests.welcome;
    assert.deepEqual(fetchFn.calls.at(-1).body, { include_password: false });
    const alert = state.panel.welcomeNote.querySelector(".alert--warning");
    assert.equal(alert.textContent, "The welcome email was not sent: The welcome email is invalid.");
  });

  it("shows the warning of the server, and leaves a signed-out admin to the login page", async () => {
    const root = page();
    root.dataset.mailConfigured = "true";
    const location = fakeLocation("/admin/users/");
    const answers = [
      jsonResponse({ sent: false, message: "The welcome email was not sent: no SMTP server or no sender is set." }),
      jsonResponse({ error: "Authentication required." }, 401),
    ];
    const fetchFn = api({
      [`POST ${USERS_URL}`]: () => jsonResponse({ ...data().created, email: "erin@lab.example" }, 201),
      [`POST ${WELCOME_URL}`]: () => answers.shift(),
    });
    const state = await mount(root, deps(fetchFn, { location }));
    await state.requests.create({ username: "erin", password: "pw", send_welcome: true });
    await state.requests.welcome;
    assert.equal(
      state.panel.welcomeNote.querySelector(".alert--warning").textContent,
      "The welcome email was not sent: no SMTP server or no sender is set.",
    );
    await state.requests.create({ username: "erin", password: "pw", send_welcome: true });
    await state.requests.welcome;
    assert.equal(location.assigned.length, 1);
    assert.equal(state.panel.welcomeNote.textContent, "Sending the welcome email to erin@lab.example…");
  });

  it("sends no welcome email unless asked for", async () => {
    const root = page();
    root.dataset.mailConfigured = "true";
    const fetchFn = api({ [`POST ${USERS_URL}`]: jsonResponse(data().created, 201) });
    const state = await mount(root, deps(fetchFn));
    assert.equal(await state.requests.create({ username: "erin", password: "pw", send_welcome: false }), null);
    assert.equal(state.requests.welcome, undefined);
    assert.equal(fetchFn.calls.filter((call) => call.method === "POST").length, 1);
    assert.equal(state.panel.welcomeNote.textContent, "");
  });

  it("offers no welcome email without the mail settings", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    type(state.panel.inputs.email, "erin@example.com");
    assert.equal(state.panel.inputs.sendWelcome.disabled, true);
  });
});
