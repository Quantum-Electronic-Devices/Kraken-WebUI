/**
 * Three-way merge of a document that changed on the server while it was edited (pages/config_edit.js).
 *
 * The values compared are form values (buildForm().read().value), so that the defaults and normalisations of the form
 * apply to all three versions alike. The comparison is per top level field.
 */

/** JSON with the keys of all objects sorted, so that the key order does not matter. */
export function canonical(value) {
  if (Array.isArray(value)) {
    return `[${value.map(canonical).join(",")}]`;
  }
  if (value && typeof value === "object") {
    const keys = Object.keys(value)
      .filter((key) => value[key] !== undefined)
      .sort();
    return `{${keys.map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`;
  }
  return value === undefined ? "undefined" : JSON.stringify(value);
}

/** Deep equality of JSON values (undefined only equals undefined). */
export function sameValue(a, b) {
  return canonical(a) === canonical(b);
}

/**
 * Compare `base` (the version the editor started from), `theirs` (the new version on the server) and `mine` (the
 * current form value) per top level field. Returns {take, keep, same, conflicts, dirty}:
 *  - take: fields the user did not touch and that changed on the server (take theirs into the form),
 *  - keep: fields only the user changed (keep mine),
 *  - same: fields both changed to the same value,
 *  - conflicts: fields both changed to different values,
 *  - dirty: whether the user changed anything at all.
 */
export function threeWay(base, theirs, mine) {
  const result = { take: [], keep: [], same: [], conflicts: [], dirty: false };
  const keys = [...new Set([...Object.keys(base), ...Object.keys(theirs), ...Object.keys(mine)])];
  for (const key of keys) {
    const untouched = sameValue(mine[key], base[key]);
    const changed = !sameValue(theirs[key], base[key]);
    result.dirty ||= !untouched;
    if (untouched) {
      if (changed) {
        result.take.push(key);
      }
    } else if (!changed) {
      result.keep.push(key);
    } else if (sameValue(mine[key], theirs[key])) {
      result.same.push(key);
    } else {
      result.conflicts.push(key);
    }
  }
  return result;
}
