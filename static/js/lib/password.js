/**
 * Random passwords, e.g. the initial password of a new user (admin/users.js), and the box of a password input with
 * an eye button that shows or hides the password (`passwordBox`).
 *
 * The characters come from `crypto.getRandomValues`, drawn without bias, from an alphabet without the characters that
 * look alike (0/O/o, 1/l/I), so that a password read from an email or a screen can be typed. 20 of the 55 characters
 * are about 115 bits. A password has an upper-case letter, a lower-case letter and a digit, and passes the password
 * validators of the server (config/settings.py AUTH_PASSWORD_VALIDATORS): it is long enough, not all digits, not a
 * common password, and too random to be similar to a username, name or email address.
 */

import { h, icon } from "./dom.js";

/** The characters of a generated password. */
export const PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789";
/** The length of a generated password. */
export const PASSWORD_LENGTH = 20;
/** The kinds of characters every generated password has. */
const REQUIRED = [/[A-Z]/, /[a-z]/, /[0-9]/];

/**
 * Return a random password of `length` characters of `alphabet` (at most 256 characters) with all kinds of
 * `REQUIRED` characters. `getRandomValues` fills a `Uint8Array` with random bytes, `crypto.getRandomValues` by default.
 */
export function generatePassword({
  length = PASSWORD_LENGTH,
  alphabet = PASSWORD_ALPHABET,
  getRandomValues = (array) => globalThis.crypto.getRandomValues(array),
} = {}) {
  // Bytes from `limit` on are skipped: each character is then equally likely
  const limit = 256 - (256 % alphabet.length);
  for (;;) {
    let password = "";
    while (password.length < length) {
      for (const byte of getRandomValues(new Uint8Array(length))) {
        if (byte < limit && password.length < length) {
          password += alphabet[byte % alphabet.length];
        }
      }
    }
    if (REQUIRED.every((pattern) => pattern.test(password))) {
      return password;
    }
  }
}

/** The accessible name of the eye button of `passwordBox`; its tooltip tells what a click does. */
export const SHOW_PASSWORD = "Show password";
export const HIDE_PASSWORD = "Hide password";

/**
 * The box of a password `input` with an eye button at its right end, inside the box, like common password fields
 * (css/kraken.css .password-box). The button is a toggle: pressed (`aria-pressed`) while the password is shown, with
 * the eye crossed out then. Its accessible name stays "Show password", as for any toggle button, whose state is
 * `aria-pressed`; its tooltip says what a click does. Returns the box, the button and `setVisible(visible)`.
 */
export function passwordBox(input) {
  const button = h("button", { type: "button", class: "password-box__toggle", aria: { label: SHOW_PASSWORD } });
  const setVisible = (visible) => {
    input.type = visible ? "text" : "password";
    button.setAttribute("aria-pressed", String(visible));
    button.title = visible ? HIDE_PASSWORD : SHOW_PASSWORD;
    button.replaceChildren(icon(visible ? "eye-off" : "eye"));
  };
  button.addEventListener("click", () => setVisible(input.type === "password"));
  setVisible(input.type !== "password");
  input.classList.add("password-box__input");
  return { el: h("span", { class: "password-box" }, input, button), button, setVisible };
}
