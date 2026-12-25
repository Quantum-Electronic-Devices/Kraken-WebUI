/**
 * Safe DOM construction helpers. Never use innerHTML: labels, topics and descriptions come from the database.
 *
 * h("a", {class: "tag", href: "/x", dataset: {id: 1}, on: {click: fn}, aria: {label: "x"}}, "text", child)
 * Attributes with the value null, undefined or false are skipped, true sets an empty attribute.
 * Styles must be set via `style: {width: "10px"}` (CSSOM), never as a style attribute (blocked by the CSP).
 */

const SVG_NS = "http://www.w3.org/2000/svg";

function apply(el, attrs) {
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) {
      continue;
    }
    if (key === "class") {
      el.setAttribute("class", Array.isArray(value) ? value.filter(Boolean).join(" ") : value);
    } else if (key === "text") {
      el.textContent = String(value);
    } else if (key === "dataset") {
      Object.assign(el.dataset, value);
    } else if (key === "style") {
      Object.assign(el.style, value);
    } else if (key === "on") {
      for (const [event, handler] of Object.entries(value)) {
        el.addEventListener(event, handler);
      }
    } else if (key === "aria") {
      for (const [name, ariaValue] of Object.entries(value)) {
        el.setAttribute(`aria-${name}`, String(ariaValue));
      }
    } else {
      el.setAttribute(key, value === true ? "" : String(value));
    }
  }
  return el;
}

function append(el, children, doc) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) {
      continue;
    }
    el.append(typeof child === "object" ? child : doc.createTextNode(String(child)));
  }
  return el;
}

/** Create an HTML element. */
export function h(tag, attrs = {}, ...children) {
  const doc = globalThis.document;
  return append(apply(doc.createElement(tag), attrs), children, doc);
}

/** Create an SVG element. */
export function s(tag, attrs = {}, ...children) {
  const doc = globalThis.document;
  return append(apply(doc.createElementNS(SVG_NS, tag), attrs), children, doc);
}

/**
 * Replace the children of `parent` with `children`, but keep each child that equals the new one at its place
 * (Node.isEqualNode). An element that is replaced loses its :hover state and its transitions start again, so a
 * repaint with unchanged content would flicker under the mouse, e.g. the hover outline of a table row.
 */
export function updateChildren(parent, children) {
  const old = [...parent.children];
  if (old.length !== children.length || parent.childNodes.length !== old.length) {
    parent.replaceChildren(...children);
    return parent;
  }
  children.forEach((child, index) => {
    if (!old[index].isEqualNode(child)) {
      old[index].replaceWith(child);
    }
  });
  return parent;
}

/** Remove all children of an element. */
export function clear(el) {
  el.replaceChildren();
  return el;
}

const ICON_PATHS = {
  check: [{ d: "M5 12.5l4.5 4.5L19 7", "stroke-width": "3" }],
  cross: [{ d: "M7 7L17 17M17 7L7 17", "stroke-width": "2.8" }],
  close: [{ d: "M6 6l12 12M18 6L6 18", "stroke-width": "2" }],
  warning: [
    { d: "M12 3l10 18H2z", "stroke-width": "2.2" },
    { d: "M12 10v4M12 17.5v.5", "stroke-width": "2.2" },
  ],
  copy: [
    { d: "M9 9h11v11H9z", "stroke-width": "2" },
    { d: "M5 15H4V4h11v1", "stroke-width": "2" },
  ],
  "chevron-up": [{ d: "M6 15l6-6 6 6", "stroke-width": "2.6" }],
  "chevron-down": [{ d: "M6 9l6 6 6-6", "stroke-width": "2.6" }],
  search: [
    { tag: "circle", cx: "11", cy: "11", r: "7", "stroke-width": "2" },
    { d: "M21 21l-4.3-4.3", "stroke-width": "2", "stroke-linecap": "butt" },
  ],
  lock: [
    { tag: "rect", x: "5", y: "11", width: "14", height: "10", rx: "2", "stroke-width": "2.4" },
    { d: "M8 11V7a4 4 0 0 1 8 0v4", "stroke-width": "2.4" },
  ],
  eye: [
    { d: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z", "stroke-width": "2" },
    { tag: "circle", cx: "12", cy: "12", r: "3", "stroke-width": "2" },
  ],
  "eye-off": [
    { d: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z", "stroke-width": "2" },
    { tag: "circle", cx: "12", cy: "12", r: "3", "stroke-width": "2" },
    { d: "M4 3l16 18", "stroke-width": "2" },
  ],
};

/**
 * Inline stroke icons shared by all pages: check (enabled), cross (disabled), close (the cross of a close button),
 * warning (unassigned / schema warning), runtime (split arrow: matched by UID at runtime), copy (copy to the
 * clipboard), chevron-up and chevron-down (the order of a sorted column), search (the magnifier of a search field),
 * lock (a setting locked by an environment variable), eye and eye-off (show or hide a password). Decorative
 * (aria-hidden) unless a `label` is given.
 */
export function icon(name, { label = null } = {}) {
  const attrs = label ? { role: "img", aria: { label } } : { aria: { hidden: "true" } };
  const root = s("svg", { viewBox: "0 0 24 24", class: `icon icon--${name}`, ...attrs });
  if (name === "runtime") {
    root.append(
      s("path", {
        d: "M12 18V14.5C12 11.5 10 9 7 9M12 14.5C12 11.5 14 9 17 9",
        fill: "none",
        stroke: "currentColor",
        "stroke-width": "2.6",
        "stroke-linecap": "round",
      }),
      s("path", { d: "M2 9L8 4.5V13.5Z M22 9L16 4.5V13.5Z", fill: "currentColor" }),
    );
    return root;
  }
  const paths = ICON_PATHS[name];
  if (!paths) {
    throw new Error(`Unknown icon ${name}`);
  }
  for (const { tag = "path", ...attrs } of paths) {
    root.append(
      s(tag, {
        fill: "none",
        stroke: "currentColor",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
        ...attrs,
      }),
    );
  }
  return root;
}

/** The enabled/disabled marker: green check "Yes" or red cross "No". */
export function stateBadge(enabled) {
  return h(
    "span",
    { class: ["state-icon", enabled ? "state-icon--enabled" : "state-icon--disabled"] },
    icon(enabled ? "check" : "cross"),
    enabled ? "Yes" : "No",
  );
}

/** The amber warning triangle with a tooltip. */
export function warningIcon(title) {
  return h("span", { class: "warning-icon", title }, icon("warning", { label: `Warning: ${title}` }));
}

/**
 * An alert box (.alert of kraken.css): the icon `iconName` and `message`, a text or nodes. `kind` is "warning",
 * "error", "info" or "note", `role` "note" (an explanation), "status" or "alert" (read out at once); `class` adds
 * classes. A `hidden` box is shown by setAlert().
 */
export function alertBox(kind, iconName, message, { role = "note", class: extra = null, hidden = false } = {}) {
  const attrs = { class: ["alert", `alert--${kind}`, extra], role, hidden };
  return h("div", attrs, icon(iconName), h("span", {}, message));
}

/** Show `message` in an alertBox() instead of its message, or hide the box for null. */
export function setAlert(box, message) {
  box.hidden = message === null;
  box.lastElementChild.textContent = message ?? "";
}

/** The red error alert of a failed load or action: a cross and `message`; `options` are those of alertBox(). */
export function errorAlert(message, options = {}) {
  return alertBox("error", "cross", message, { role: "alert", ...options });
}

/**
 * A search field with the magnifier (.search-box of kraken.css): {el, input}. `label` is its accessible name, `attrs`
 * are those of the input, e.g. the placeholder.
 */
export function searchBox(label, attrs) {
  const input = h("input", { class: "search-box__input", type: "search", ...attrs });
  const el = h("label", { class: "search-box" }, icon("search"), h("span", { class: "visually-hidden" }, label), input);
  return { el, input };
}

/**
 * The cross in the upper right corner of a panel or a dialog that closes it with `onClick`. `label` is its accessible
 * name, e.g. "Close details"; the tooltip is "Close".
 */
export function closeButton(label, onClick) {
  return h(
    "button",
    { type: "button", class: "close-button", title: "Close", aria: { label }, on: { click: onClick } },
    icon("close"),
  );
}

/** Open a <dialog> as a modal one. Without the dialog API (old browsers, tests) it only gets its `open` attribute. */
export function openModal(dialog) {
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
  } else {
    dialog.setAttribute("open", "");
  }
}

/** Close a <dialog> opened with openModal(); its "close" event follows in either case. */
export function closeModal(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.removeAttribute("open");
    dialog.dispatchEvent(new Event("close"));
  }
}
