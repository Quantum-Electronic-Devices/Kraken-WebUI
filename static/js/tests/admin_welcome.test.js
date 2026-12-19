import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { WELCOME_HINT, WELCOME_NO_ADDRESS, WELCOME_NO_MAIL, createPanel } from "../admin/users.js";
import { copyButton } from "../lib/clipboard.js";
import { PASSWORD_ALPHABET, PASSWORD_LENGTH, generatePassword } from "../lib/password.js";
import { mount } from "../pages/admin_users.js";
import { USERS_URL, data } from "./admin_fixtures.js";
import { api, deps, page } from "./admin_users_helpers.js";
import { click, jsonResponse, tick, type } from "./helpers.js";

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
    assert.equal(password.type, "text");
    assert.equal(show.textContent, "Hide");
    assert.equal(copy.hidden, false);
    click(copy);
    await tick();
    assert.deepEqual(written, ["Generated-Pass-42"]);
    click(show);
    assert.equal(password.type, "password");
    assert.equal(show.textContent, "Show");
    click(show);
    assert.equal(password.type, "text");
    type(password, "");
    assert.equal(copy.hidden, true);
    type(password, "typed-by-carol");
    assert.equal(copy.hidden, false);
    await panel.submit();
    assert.equal(password.value, "");
    assert.equal(password.type, "password");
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

  it("shows the result of the welcome email", async () => {
    const panel = createPanel({ onCreate: async () => null, mailConfigured: true });
    panel.showWelcome({ sent: true, message: "Sent a welcome email to bob@example.com." });
    assert.equal(
      panel.welcomeNote.querySelector(".admin-created").textContent,
      "Sent a welcome email to bob@example.com.",
    );
    panel.showWelcome({ sent: false, message: "The welcome email could not be sent." });
    const alert = panel.welcomeNote.querySelector(".alert--warning");
    assert.equal(alert.getAttribute("role"), "alert");
    assert.equal(alert.textContent, "The welcome email could not be sent.");
    // A new submit clears it
    await panel.submit();
    assert.equal(panel.welcomeNote.children.length, 0);
  });
});

describe("users page with the welcome email", () => {
  it("tells the panel whether emails can be sent and shows the result of the email", async () => {
    const root = page();
    root.dataset.mailConfigured = "true";
    const welcome = { sent: false, message: "The welcome email could not be sent through the SMTP server." };
    const answers = [
      jsonResponse({ ...data().created, welcome_email: welcome }, 201),
      jsonResponse({ ...data().created, id: "frank-id", username: "frank" }, 201),
    ];
    const fetchFn = api({ [`POST ${USERS_URL}`]: () => answers.shift() });
    const state = await mount(root, deps(fetchFn));
    type(state.panel.inputs.email, "erin@example.com");
    assert.equal(state.panel.inputs.sendWelcome.checked, true);
    assert.equal(await state.create({ username: "erin", password: "pw", send_welcome: true }), null);
    const erin = state.users.find((user) => user.username === "erin");
    assert.equal("welcome_email" in erin, false);
    assert.equal(state.panel.welcomeNote.textContent, welcome.message);
    assert.equal(await state.create({ username: "frank", password: "pw" }), null);
    assert.equal(state.panel.welcomeNote.textContent, "");
  });

  it("offers no welcome email without the mail settings", async () => {
    const root = page();
    const state = await mount(root, deps(api()));
    type(state.panel.inputs.email, "erin@example.com");
    assert.equal(state.panel.inputs.sendWelcome.disabled, true);
  });
});
