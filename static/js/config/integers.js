/**
 * Whole numbers that JavaScript cannot represent exactly: beyond 2^53 - 1 they are rounded when they are read, so the
 * editor would save another number than the one entered. They are refused instead.
 */

/** The error of a whole number (as text) that would be rounded, or null. */
export function integerError(text) {
  return Number.isSafeInteger(Number(text))
    ? null
    : `The number ${text} is too large: whole numbers are only exact up to ±${Number.MAX_SAFE_INTEGER}`;
}

/** The error of the first whole number of a (valid) JSON text that would be rounded, or null. */
export function jsonIntegerError(json) {
  const withoutStrings = json.replace(/"(?:\\.|[^"\\])*"/g, '""');
  const numbers = withoutStrings.match(/-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?/g) ?? [];
  const rounded = numbers.find((text) => /^-?\d+$/.test(text) && integerError(text));
  return rounded ? integerError(rounded) : null;
}
