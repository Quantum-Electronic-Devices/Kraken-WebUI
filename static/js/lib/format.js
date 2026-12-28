/** Formatting helpers shared by all pages. */

// Tinkerforge encodes UIDs in base58 with this alphabet (no 0, O, I, l), as shown by Brick Viewer.
const TINKERFORGE_ALPHABET = "123456789abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ";

/** Encode a Tinkerforge UID (non-negative integer) in Tinkerforge's base58. */
export function base58(uid) {
  let value = BigInt(uid);
  if (value < 0n) {
    throw new RangeError("UID must not be negative");
  }
  if (value === 0n) {
    return TINKERFORGE_ALPHABET[0];
  }
  let out = "";
  while (value > 0n) {
    out = TINKERFORGE_ALPHABET[Number(value % 58n)] + out;
    value /= 58n;
  }
  return out;
}

/**
 * "192.168.1.40:1234": a host with its port. An IPv6 address is put in brackets, "[2001:db8::1]:1234", so that the
 * port can be told from the address.
 */
export function hostAddress(hostname, port) {
  const host = String(hostname);
  return `${host.includes(":") && !host.startsWith("[") ? `[${host}]` : host}:${port}`;
}

/** The address of a sensor host: "192.168.1.40:1234", the "board gpib0" of a Linux-GPIB host, or "" without one. */
export function sensorHostAddress({ hostname, port, board }) {
  if (hostname !== null && hostname !== undefined) {
    return hostAddress(hostname, port);
  }
  return board === null || board === undefined ? "" : `board ${board}`;
}

/**
 * The address of a sensor host with its GPIB address: "192.168.1.40:1234 · pad 22", an IPv6 address in brackets, or
 * "board gpib0 · pad 5". A `sad` of 0 is disabled and left out. Empty if it has none.
 */
export function addressText({ hostname, port, board, pad, sad }) {
  const parts = [
    sensorHostAddress({ hostname, port, board }),
    pad === null || pad === undefined ? "" : `pad ${pad}`,
    sad ? `sad ${sad}` : "",
  ];
  return parts.filter((part) => part).join(" · ");
}

/** Format a measured value with up to `digits` significant digits. null/NaN/undefined become an en dash. */
export function formatValue(value, unit = "", digits = 6) {
  if (value === null || value === undefined || (typeof value === "number" && !Number.isFinite(value))) {
    return "–";
  }
  const text = typeof value === "number" ? Number(value.toPrecision(digits)).toString() : String(value);
  return unit ? `${text} ${unit}` : text;
}

/**
 * The exponent (a multiple of 3) of the engineering notation of numbers up to the magnitude of `value`, e.g. 3 for
 * 1500 or -1500 (1.5e3): used from 1000 up and from 0.001 down, else 0. Infinity for an infinite value, NaN for NaN.
 */
export function engineeringExponent(value) {
  const magnitude = Math.abs(value);
  if (Number.isNaN(magnitude) || magnitude === Infinity) {
    return magnitude;
  }
  if (magnitude === 0 || (magnitude > 1e-3 && magnitude < 1e3)) {
    return 0;
  }
  // The decimal exponent of toExponential() is exact, unlike Math.log10() for some powers of ten
  const decimal = Number(magnitude.toExponential().split("e")[1]);
  return Math.floor(decimal / 3) * 3;
}

/** The exponent to show a number up to the magnitude of `value` with: that of engineeringExponent(), 0 if infinite. */
export function notationExponent(value) {
  const exponent = engineeringExponent(value);
  return Number.isFinite(exponent) ? exponent : 0;
}

/** A value in engineering notation from 1000 up and from 0.001 down, e.g. "1.5e3 V". */
export function formatEngineering(value, unit = "") {
  // Not a number, or NaN and infinite values, which formatValue() shows as "–"
  const exponent = typeof value === "number" ? notationExponent(value) : 0;
  if (exponent === 0) {
    return formatValue(value, unit);
  }
  let mantissa = Number((value / 10 ** exponent).toPrecision(6));
  let shift = exponent;
  if (Math.abs(mantissa) >= 1000) {
    // Rounded up to the next power of ten, e.g. 999.9999e3 → 1e6
    mantissa = Number((mantissa / 1000).toPrecision(6));
    shift += 3;
  }
  return formatValue(`${mantissa}e${shift}`, unit);
}

/** Two digits: "07". */
export function pad2(number) {
  return String(number).padStart(2, "0");
}

/** The local time of a Date as "HH:MM:SS", without `seconds` as "HH:MM"; "–" without a valid date. */
export function formatClock(date, { seconds = true } = {}) {
  if (!(date instanceof Date) || Number.isNaN(date.getTime())) {
    return "–";
  }
  const time = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  return seconds ? `${time}:${pad2(date.getSeconds())}` : time;
}

/**
 * Format an ISO 8601 date-time or a unix timestamp (seconds) as "YYYY-MM-DD HH:MM" in local time, with `seconds` as
 * "YYYY-MM-DD HH:MM:SS".
 */
export function formatDateTime(value, { seconds = false } = {}) {
  if (value === null || value === undefined || value === "") {
    return "–";
  }
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "–";
  }
  const day = `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
  return `${day} ${formatClock(date, { seconds })}`;
}

/**
 * A unix timestamp (seconds) in ISO 8601 (UTC), "2023-11-14T22:13:27.900Z". null if it is beyond the dates of
 * JavaScript (±8.64e15 ms around 1970), for which `toISOString()` throws: the server accepts every finite timestamp.
 */
export function isoTime(timestamp) {
  const date = new Date(Math.round(timestamp * 1000));
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

/** A duration in seconds as "42 s", "3 min", "2 h" or "5 d", rounded down. */
export function formatDuration(seconds) {
  const units = [
    [86400, "d"],
    [3600, "h"],
    [60, "min"],
  ];
  const [size, name] = units.find(([unit]) => seconds >= unit) ?? [1, "s"];
  return `${Math.floor(seconds / size)} ${name}`;
}

/** A message rate in Hz as "12 msg/s" or "0.2 msg/s". */
export function formatRate(rate) {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) {
    return "–";
  }
  return `${rate >= 10 ? Math.round(rate) : Number(rate.toPrecision(2))} msg/s`;
}

/** "1 unsaved change", "2 unsaved changes" */
export function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** The first letter in upper case: "someone" → "Someone". */
export function capitalize(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Who did something, at the start of a sentence: one of the generic `phrases` (e.g. "someone") gets a capital, a
 * username is shown as it is, as usernames are case-sensitive: "alice changed …", "Someone changed …".
 */
export function sentenceSubject(name, phrases) {
  return phrases.includes(name) ? capitalize(name) : name;
}
