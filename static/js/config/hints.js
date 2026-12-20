/** The short help text below a form field: type, required/optional, unique and constraints. */

const NBSP = " ";

/**
 * Format a number with digit groups of three for numbers with five or more integer digits:
 * 4294967.295 -> "4 294 967.295".
 */
export function formatNumber(value) {
  const [int, frac] = String(value).split(".");
  const digits = int.replace("-", "");
  const grouped = digits.length >= 5 ? digits.replace(/\B(?=(\d{3})+$)/g, NBSP) : digits;
  return `${int.startsWith("-") ? "-" : ""}${grouped}${frac === undefined ? "" : `.${frac}`}`;
}

/** Describe the constraints of a descriptor, e.g. "0 … 4 294 967.295", "≥ 0", "> 0", "length ≤ 10". */
export function constraintText(constraints = {}) {
  const parts = [];
  const lower = constraints.minimum ?? constraints.exclusiveMinimum;
  const upper = constraints.maximum ?? constraints.exclusiveMaximum;
  const lowerOp = constraints.minimum === undefined ? ">" : "≥";
  const upperOp = constraints.maximum === undefined ? "<" : "≤";
  if (lower !== undefined && upper !== undefined) {
    const left = lowerOp === "≥" ? formatNumber(lower) : `> ${formatNumber(lower)}`;
    const right = upperOp === "≤" ? formatNumber(upper) : `< ${formatNumber(upper)}`;
    parts.push(`${left} … ${right}`);
  } else if (lower !== undefined) {
    parts.push(`${lowerOp} ${formatNumber(lower)}`);
  } else if (upper !== undefined) {
    parts.push(`${upperOp} ${formatNumber(upper)}`);
  }
  if (constraints.multipleOf !== undefined) {
    parts.push(`multiple of ${formatNumber(constraints.multipleOf)}`);
  }
  for (const [min, max, what] of [
    ["minLength", "maxLength", "length"],
    ["minItems", "maxItems", "items"],
  ]) {
    if (constraints[min] !== undefined && constraints[max] !== undefined) {
      parts.push(`${what} ${constraints[min]} … ${constraints[max]}`);
    } else if (constraints[min] !== undefined) {
      parts.push(`${what} ≥ ${constraints[min]}`);
    } else if (constraints[max] !== undefined) {
      parts.push(`${what} ≤ ${constraints[max]}`);
    }
  }
  if (constraints.pattern !== undefined) {
    parts.push(`pattern ${constraints.pattern}`);
  }
  return parts.join(" · ");
}

const TYPE_LABELS = {
  uuid: "UUID",
  datetime: "date-time (ISO 8601)",
  "int-or-string": "integer or string",
  reference: "reference",
  select: "choice",
};

/** The type of a descriptor in words. */
export function typeLabel(desc) {
  if (desc.widget === "json") {
    return desc.type === "array" ? "JSON list" : desc.type === "object" ? "JSON object" : "JSON";
  }
  return TYPE_LABELS[desc.widget] ?? desc.type;
}

/**
 * The parts of the hint of a field. `compact` (fields inside list items and map entries) leaves out the type of
 * scalars, as in "required · 0 … 4 294 967.295" or "optional". `unique` marks a unique field, `uniqueAmong` names the
 * documents it is unique among if not all of them, as in "unique among enabled hosts".
 */
export function hintParts(desc, { compact = false, unique = false, uniqueAmong = "" } = {}) {
  const parts = [];
  if (!compact || desc.widget === "json") {
    parts.push(typeLabel(desc));
  }
  const optional = !desc.required || desc.nullable;
  if (optional) {
    parts.push("optional");
  } else {
    parts.push("required");
  }
  if (unique) {
    parts.push(uniqueAmong ? `unique among ${uniqueAmong}` : "unique");
  }
  // "required" already says that a required text must not be empty: "length ≥ 1" would repeat it
  const { minLength, ...others } = desc.constraints ?? {};
  const constraints = constraintText(!optional && minLength === 1 ? others : desc.constraints);
  if (constraints) {
    parts.push(constraints);
  }
  return parts;
}
