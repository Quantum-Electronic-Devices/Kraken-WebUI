/** Map the validation errors of the API (pydantic errors, see configdb/views.py) to the fields of a form. */

import { markControl } from "./form.js";

// Tags of union members in pydantic locations: "list[FunctionCall]", "function-after[...]", or scalar type names.
const SCALAR_TAGS = new Set(["int", "str", "constrained-int", "constrained-str", "float", "bool", "none"]);

function isTag(segment, index, loc) {
  return (
    typeof segment === "string" &&
    (segment.includes("[") || (index === loc.length - 1 && index > 0 && SCALAR_TAGS.has(segment)))
  );
}

/**
 * A location without union tags, as text: ["on_connect", "list[FunctionCall]", 0, "timeout"] -> "on_connect.0.timeout".
 */
export function locText(loc) {
  const parts = loc.filter((segment, index) => !isTag(segment, index, loc));
  return parts.length ? parts.join(".") : "document";
}

/**
 * Drop the errors of the `list[None]` alternative (the daemon's alias for an empty list): when a list is not empty
 * it is noise next to the errors of the real list type.
 */
export function relevantErrors(details) {
  const errors = Array.isArray(details) ? details.filter((error) => error && Array.isArray(error.loc)) : [];
  const useful = errors.filter(
    (error) => !error.loc.some((segment) => typeof segment === "string" && /^list\[none\]$/i.test(segment)),
  );
  return useful.length ? useful : errors;
}

const MESSAGES = {
  greater_than_equal: (ctx) => `Must be ≥ ${ctx.ge}`,
  greater_than: (ctx) => `Must be > ${ctx.gt}`,
  less_than_equal: (ctx) => `Must be ≤ ${ctx.le}`,
  less_than: (ctx) => `Must be < ${ctx.lt}`,
  missing: () => "This field is required",
};

/** A short message for the field itself, e.g. "Must be ≥ 0". The summary keeps pydantic's message. */
export function fieldMessage(error) {
  const short = MESSAGES[error.type];
  return short && (error.ctx || error.type === "missing") ? short(error.ctx) : error.msg;
}

/**
 * Mark the fields of the errors in the form. Errors at the same field are combined. Returns the summary entries
 * [{path, message, control}] in the order of the errors; `control` is null if no field matches.
 */
export function applyErrors(form, details) {
  const entries = relevantErrors(details).map((error) => ({
    path: locText(error.loc),
    message: error.msg,
    short: fieldMessage(error),
    control: form.locate(error.loc),
  }));
  const byControl = new Map();
  for (const entry of entries.filter((item) => item.control)) {
    const messages = byControl.get(entry.control) ?? [];
    if (!messages.includes(entry.short)) {
      messages.push(entry.short);
    }
    byControl.set(entry.control, messages);
  }
  for (const [control, messages] of byControl) {
    markControl(control, messages.join(" or "));
  }
  return entries;
}

/** Mark the client-side errors of `form.read()`. Returns the summary entries. */
export function applyClientErrors(errors) {
  for (const error of errors) {
    markControl(error.control, error.message);
  }
  return errors.map((error) => ({ path: locText(error.path), message: error.message, control: error.control }));
}

/**
 * Mark the fields of a duplicate (409): `details` has the names of the `fields` that must be unique, the documents
 * `among` which they must be, e.g. "enabled hosts", and where the value is (`loc`), if the server knows it, e.g. the
 * topic of the second channel. Returns the summary entries.
 */
export function applyDuplicate(form, details) {
  const fields = details?.fields ?? [];
  // The fields by their own name, e.g. "topic" for the topics of the channels ("channels.topic")
  const names = fields.map((name) => name.split(".").pop());
  const among = details?.among;
  const loc = details?.loc;
  return fields.map((name) => {
    const control = form.locate(loc ?? [name]);
    const message = among
      ? `Must be unique among ${among}: another one has the same ${names.join(" and ")}`
      : `Must be unique: another document has the same ${names.join(" and ")}`;
    if (control) {
      markControl(control, message);
    }
    return {
      path: loc ? locText(loc) : name,
      message: among ? `already used by another of the ${among}` : "already used by another document",
      control,
    };
  });
}
