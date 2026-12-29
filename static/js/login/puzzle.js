/**
 * The puzzle of the sign-in: find a counter whose hash is below 2^64 / effort. It is the puzzle auction of XiaoFeng
 * Wang and Michael K. Reiter, "Defending against denial-of-service attacks with puzzle auctions", IEEE Symposium on
 * Security and Privacy, 2003, https://doi.org/10.1109/SECPRI.2003.1199329. The server side, with the details, is
 * core/login_puzzle.py.
 */

/** The username as the login form of the server reads it (Django's UsernameField). */
export function normalizeUsername(input) {
  return input.trim().normalize("NFKC");
}

export function toHex(bytes) {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function fromHex(hex) {
  return Uint8Array.from({ length: hex.length / 2 }, (_, i) => parseInt(hex.slice(2 * i, 2 * i + 2), 16));
}

// Only exists on pages served via HTTPS or from localhost
async function sha256(bytes) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
}

/** The challenge for the hexadecimal `seed` and `nonce` and the normalized `username`. */
export function makeChallenge(seed, username, nonce) {
  const fields = [fromHex(seed), new TextEncoder().encode(username), fromHex(nonce)];
  const message = new Uint8Array(fields.reduce((size, field) => size + 4 + field.length, 0));
  let at = 0;
  for (const field of fields) {
    new DataView(message.buffer).setUint32(at, field.length);
    message.set(field, at + 4);
    at += 4 + field.length;
  }
  return sha256(message);
}

/** The seed of the HashWX function with this `number`. */
export function functionSeed(challenge, number) {
  const message = new Uint8Array(challenge.length + 8);
  message.set(challenge);
  new DataView(message.buffer).setBigUint64(challenge.length, BigInt(number), true);
  return sha256(message);
}
