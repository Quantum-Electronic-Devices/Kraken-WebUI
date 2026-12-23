/**
 * The handling of a version saved elsewhere while a form is edited, after its three-way merge (lib/merge.js): the
 * banner "… changed … while you were editing" with its buttons, the box of the other value below a field both changed,
 * the conflicts that are open (fieldConflicts) and the mark of a field that took the new value.
 * Used by the configuration editor (pages/config_edit.js), the service settings (pages/admin_settings.js), the users
 * (pages/admin_users.js) and the profile (pages/profile.js).
 *
 * The elements are styled by the classes `merge-…` of css/kraken.css. Each also gets the class `<prefix>-…` of its
 * page, with the `prefix` "config" or "admin": for what a page styles differently (css/pages/admin.css) and for its
 * tests.
 */

import { ApiError } from "./api.js";
import { h } from "./dom.js";
import { formatClock, plural } from "./format.js";
import { bannerSummary, displayValue } from "./merge.js";

/** Whether a change was refused because the version it was based on was changed meanwhile (412). */
export const isStale = (error) => error instanceof ApiError && error.status === 412;

/** The classes of an element: the shared one and the one of the page, "merge-banner admin-banner". */
const cls = (prefix, name) => `merge-${name} ${prefix}-${name}`;

/** A small button of a conflict or the banner, with the class `<prefix>-<name>`. */
export function mergeButton(prefix, name, label, onClick) {
  return h(
    "button",
    { type: "button", class: `button button--small ${prefix}-${name}`, on: { click: onClick } },
    label,
  );
}

/**
 * The box of a conflict: `title` (e.g. "alice set"), the value of the other version and the buttons "Use theirs" and
 * "Keep mine". An empty text is shown as `empty` if given.
 */
export function conflictBox(prefix, { title, value, empty = null, onUseTheirs, onKeepMine }) {
  return h(
    "div",
    { class: cls(prefix, "theirs") },
    h("strong", { class: cls(prefix, "theirs__who") }, title),
    h("code", { class: cls(prefix, "theirs__value") }, value === "" && empty !== null ? empty : displayValue(value)),
    h(
      "span",
      { class: cls(prefix, "theirs__actions") },
      mergeButton(prefix, "use-theirs", "Use theirs", onUseTheirs),
      mergeButton(prefix, "keep-mine", "Keep mine", onKeepMine),
    ),
  );
}

/**
 * The open conflicts of a form, kept in the Map `open`: field name -> {title, value, box}. `fieldOf(name)` is the
 * element of a field, which gets the class `<prefix>-conflict`; `banner` is the element of mergeBanner(). Returns
 * {show, drop, resolve}:
 *  - `show(name, {title, value, empty, useTheirs, place})` shows the box of conflictBox() at the end of the field, or
 *    where `place(box, previous)` puts it. "Use theirs" runs `useTheirs`; both buttons resolve the conflict.
 *  - `drop(name)` removes a conflict,
 *  - `resolve(name)` as well, and the banner goes with the last one; then `onChange` runs.
 */
export function fieldConflicts(prefix, open, { banner, fieldOf, onChange }) {
  const drop = (name) => {
    open.get(name)?.box.remove();
    fieldOf(name)?.classList.remove(`${prefix}-conflict`);
    open.delete(name);
  };
  const resolve = (name) => {
    drop(name);
    // The banner was about the conflicts: it goes with the last one
    banner.hidden ||= open.size === 0;
    onChange();
  };
  const show = (name, { title, value, empty, useTheirs, place }) => {
    const previous = open.get(name)?.box;
    const onUseTheirs = () => (useTheirs(), resolve(name));
    const box = conflictBox(prefix, { title, value, empty, onUseTheirs, onKeepMine: () => resolve(name) });
    fieldOf(name).classList.add(`${prefix}-conflict`);
    if (place) {
      place(box, previous);
    } else {
      previous?.remove();
      fieldOf(name).append(box);
    }
    open.set(name, { title, value, box });
  };
  return { show, drop, resolve };
}

/**
 * Mark a field that took the value of the version saved elsewhere: `field` gets the class `merge-updated` (its input
 * is tinted) and the tag "updated by <user>" ("updated" if the user is not known) goes right after `anchor`, the label
 * of the field or the last node in it. A field marked again keeps one tag. The mark goes with the next edit of the
 * field (an input event in it) or with clearUpdated().
 */
export function markUpdated(prefix, field, anchor, user = null) {
  const text = user ? `updated by ${user}` : "updated";
  const tag = field.querySelector(`.${prefix}-updated-tag`);
  if (tag) {
    tag.textContent = text;
  } else {
    anchor.after(h("span", { class: cls(prefix, "updated-tag") }, text));
  }
  field.classList.add("merge-updated", `${prefix}-updated`);
  field.addEventListener("input", () => clearUpdated(prefix, field), { once: true });
}

/** Remove the mark of markUpdated() from a field. */
export function clearUpdated(prefix, field) {
  field.classList.remove("merge-updated", `${prefix}-updated`);
  field.querySelector(`.${prefix}-updated-tag`)?.remove();
}

/**
 * When a version was saved, for the banner: "14:32:07" (local time) of an ISO 8601 time, or of `fallback` (a Date) if
 * the time is missing or invalid.
 */
export function clockTime(value, fallback = new Date()) {
  const parsed = value ? new Date(value) : null;
  const date = parsed && !Number.isNaN(parsed.getTime()) ? parsed : fallback;
  return formatClock(date);
}

/**
 * The banner, hidden until `show()`. Returns {el, show, setConflicts}:
 *  - `show(title, name, counts)` shows the sentence `title` and what happened to the fields, see bannerSummary(),
 *  - `setConflicts(count)` offers "Review conflicts" (`onReview`) while there are conflicts and "Dismiss" otherwise.
 * "Discard mine, load theirs" (`onDiscard`) is always offered.
 */
export function mergeBanner(prefix, { onReview, onDiscard }) {
  const el = h("div", { class: `alert alert--warning ${cls(prefix, "banner")}`, role: "alert", hidden: true });
  const reviewButton = mergeButton(prefix, "review", "Review conflicts", onReview);
  const discardButton = mergeButton(prefix, "discard", "Discard mine, load theirs", onDiscard);
  const dismissButton = mergeButton(prefix, "dismiss", "Dismiss", () => (el.hidden = true));
  return {
    el,
    show(title, name, counts) {
      el.hidden = false;
      el.replaceChildren(
        h("div", { class: cls(prefix, "banner__body") }, h("strong", {}, title), " ", bannerSummary(name, counts)),
        h("div", { class: cls(prefix, "banner__actions") }, reviewButton, discardButton, dismissButton),
      );
    },
    setConflicts(count) {
      reviewButton.hidden = count === 0;
      dismissButton.hidden = count > 0;
    },
  };
}

/** How long a confirmation like "Saved" stays before it fades away, in ms. */
export const STATUS_FADE_AFTER = 3000;
/** How long the fading takes, in ms: the duration of the transition of `.status-fading` (kraken.css). */
export const STATUS_FADE_DURATION = 600;

/**
 * Return the function that sets the text next to the save button: `setStatus(text, kind)` with `kind` e.g. "warning"
 * adds the class `<base>--<kind>`. A confirmation (no `kind`, e.g. "Saved") or a note (`kind` "muted") fades away after
 * `STATUS_FADE_AFTER`; a warning stays until the status is set again. Setting the status cancels a pending fade.
 */
export function statusSetter(
  status,
  base,
  { setTimeoutFn = globalThis.setTimeout, clearTimeoutFn = globalThis.clearTimeout } = {},
) {
  let timers = [];
  const later = (ms, run) => {
    const timer = setTimeoutFn(run, ms);
    timer?.unref?.(); // Node (tests): a pending fade does not keep the process alive
    timers.push(timer);
  };
  return (text, kind = null) => {
    for (const timer of timers) {
      clearTimeoutFn(timer);
    }
    timers = [];
    status.textContent = text;
    status.className = kind ? `${base} ${base}--${kind}` : base;
    if (text && (kind === null || kind === "muted")) {
      later(STATUS_FADE_AFTER, () => {
        status.classList.add("status-fading");
        later(STATUS_FADE_DURATION, () => {
          status.textContent = "";
          status.className = base;
        });
      });
    }
  };
}

/** The status while conflicts are unresolved: "Resolve 2 conflicts to save". */
export function resolveText(count) {
  return `Resolve ${plural(count, "conflict")} to save`;
}
