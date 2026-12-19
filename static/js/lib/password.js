/**
 * Random passwords, e.g. the initial password of a new user (admin/users.js).
 *
 * The characters come from `crypto.getRandomValues`, drawn without bias, from an alphabet without the characters that
 * look alike (0/O/o, 1/l/I), so that a password read from an email or a screen can be typed. 20 of the 55 characters
 * are about 115 bits. A password has an upper-case letter, a lower-case letter and a digit, and passes the password
 * validators of the server (config/settings.py AUTH_PASSWORD_VALIDATORS): it is long enough, not all digits, not a
 * common password, and too random to be similar to a username, name or email address.
 */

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
