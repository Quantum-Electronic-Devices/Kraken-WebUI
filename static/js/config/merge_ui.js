/**
 * The elements the pages show after a three-way merge (config/merge.js) of a version saved elsewhere: the banner
 * "… changed … while you were editing" with its buttons, the box of the other value below a field both changed, and
 * the mark of a field that took the new value.
 * Used by the configuration editor (pages/config_edit.js), the service settings (pages/admin_settings.js), the users
 * (pages/admin_users.js) and the profile (pages/profile.js).
 *
 * The elements are styled by the classes `merge-…` of css/kraken.css. Each also gets the class `<prefix>-…` of its
 * page, with the `prefix` "config" or "admin": for what a page styles differently (css/pages/admin.css) and for its
 * tests.
 */

import { h } from "../lib/dom.js";
import { plural } from "../lib/format.js";
import { bannerSummary, displayValue } from "./merge.js";

/** The classes of an element: the shared one and the one of the page, "merge-banner admin-banner". */
const cls = (prefix, name) => `merge-${name} ${prefix}-${name}`;

function button(prefix, name, label, onClick) {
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
      button(prefix, "use-theirs", "Use theirs", onUseTheirs),
      button(prefix, "keep-mine", "Keep mine", onKeepMine),
    ),
  );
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
 * The banner, hidden until `show()`. Returns {el, show, setConflicts}:
 *  - `show(title, name, counts)` shows the sentence `title` and what happened to the fields, see bannerSummary(),
 *  - `setConflicts(count)` offers "Review conflicts" (`onReview`) while there are conflicts and "Dismiss" otherwise.
 * "Discard mine, load theirs" (`onDiscard`) is always offered.
 */
export function mergeBanner(prefix, { onReview, onDiscard }) {
  const el = h("div", { class: `alert alert--warning ${cls(prefix, "banner")}`, role: "alert", hidden: true });
  const reviewButton = button(prefix, "review", "Review conflicts", onReview);
  const discardButton = button(prefix, "discard", "Discard mine, load theirs", onDiscard);
  const dismissButton = button(prefix, "dismiss", "Dismiss", () => (el.hidden = true));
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
