/** Sorting helpers shared by all pages. */

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/**
 * Compare two texts like naturalCompare(), but without its tie-break: 0 for texts that only differ in case or accents,
 * so that the caller can break the tie, e.g. by another column.
 */
export const naturalKeyCompare = collator.compare;

/**
 * Compare two texts in natural order, like `natural_key()` of core/sorting.py: case insensitive and numbers by their
 * value, "Lab 2" before "lab 10". Texts that only differ in case or accents, "Lab" and "lab", are ordered by their code
 * units, so that the order does not depend on the order of the input. For `Array.prototype.sort()`.
 */
export function naturalCompare(a, b) {
  return naturalKeyCompare(a, b) || (a < b ? -1 : a > b ? 1 : 0);
}
