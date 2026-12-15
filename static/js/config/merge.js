/**
 * Three-way merge of a document that changed on the server while it was edited (pages/config_edit.js), also used for
 * the service settings (pages/admin_settings.js).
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

/** The status next to the save button when nothing changed: nothing is sent (pages/config_edit.js, pages/admin_settings.js). */
export const NO_CHANGES = "No changes to save";

/**
 * The top level fields of `mine` that differ from `base`, the version the edits started from, for a partial update
 * (`PATCH`): {changes: {field: value of mine}, removed: [fields of base that mine no longer has]}. A partial update keeps
 * the fields it does not name, so it cannot remove fields.
 */
export function changedFields(base, mine) {
  const changes = Object.fromEntries(Object.entries(mine).filter(([key, value]) => !sameValue(value, base[key])));
  const removed = Object.keys(base).filter((key) => base[key] !== undefined && mine[key] === undefined);
  return { changes, removed };
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** A value of the other version as shown in a conflict box. */
export function displayValue(value) {
  if (value === null || value === undefined) {
    return "none";
  }
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** The second sentence of the "changed while you were editing" banner. */
export function bannerSummary(name, { conflicts = 0, taken = 0, raw = false } = {}) {
  if (raw) {
    return "Your raw JSON could not be parsed, so your changes could not be compared. Fix it and go back to the form, or discard your changes.";
  }
  const parts = [];
  if (conflicts) {
    parts.push(
      `${plural(conflicts, "field")} you changed ${conflicts === 1 ? "was" : "were"} also changed by ${name}. Pick a value for each before saving.`,
    );
  }
  if (taken) {
    parts.push(`${plural(taken, "field")} you did not touch ${taken === 1 ? "was" : "were"} updated to the new value.`);
  }
  if (!conflicts) {
    parts.push("Your changes are kept and will be saved on top of the new version.");
  }
  return parts.join(" ");
}
