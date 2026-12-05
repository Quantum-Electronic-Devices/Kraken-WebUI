/** Building blocks shared by the admin pages (pages/admin_settings.js and pages/admin_users.js). */

import { ApiError, loginRedirect } from "../lib/api.js";
import { h, icon, s } from "../lib/dom.js";

/** "1 unsaved change", "2 unsaved changes" */
export function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** The padlock of settings locked by an environment variable. */
export function lockIcon() {
  const attrs = { fill: "none", stroke: "currentColor", "stroke-width": "2.4", "stroke-linecap": "round" };
  return s(
    "svg",
    { viewBox: "0 0 24 24", class: "icon icon--lock", aria: { hidden: "true" } },
    s("rect", { x: "5", y: "11", width: "14", height: "10", rx: "2", ...attrs }),
    s("path", { d: "M8 11V7a4 4 0 0 1 8 0v4", ...attrs }),
  );
}

/** An error alert box. */
export function errorAlert(message) {
  return h("div", { class: "alert alert--error", role: "alert" }, icon("warning"), h("span", {}, message));
}

/** Show `message` in an alert element (or hide it for null). */
export function setAlert(el, message) {
  el.hidden = message === null;
  el.replaceChildren(...(message === null ? [] : [icon("warning"), h("span", {}, message)]));
}

/** Send the user to the login page if the session expired. Returns true if the error was handled. */
export function handleAuthError(error, location) {
  if (error instanceof ApiError && error.status === 401) {
    loginRedirect(location);
    return true;
  }
  return false;
}

/**
 * The tab row of the admin pages with an action area at its right end.
 *
 * Returns {el, actions, setCount}: `actions` is the container of the page's save controls, `setCount(n)` updates the
 * number of users shown on the "Users and roles" tab.
 */
export function adminTabs({ active, settingsUrl, usersUrl, userCount }) {
  const count = h("span", { class: ["count", active === "users" ? "count--current" : null] }, String(userCount));
  const tab = (name, href, ...label) => h("a", { class: "tabs__tab", href, aria: active === name ? { current: "page" } : null }, ...label);
  const actions = h("div", { class: "admin-tabbar__actions" });
  const el = h(
    "div",
    { class: "admin-tabbar" },
    h(
      "nav",
      { class: "tabs admin-tabbar__tabs", aria: { label: "Admin sections" } },
      tab("settings", settingsUrl, "Service settings"),
      tab("users", usersUrl, "Users and roles ", count),
    ),
    actions,
  );
  return {
    el,
    actions,
    setCount: (value) => {
      count.textContent = String(value);
    },
  };
}

/** Ask before leaving the page while `hasChanges()` is true. Returns the handler (for tests). */
export function guardUnload(win, hasChanges) {
  const handler = (event) => {
    if (hasChanges()) {
      event.preventDefault();
      event.returnValue = "";
    }
  };
  win?.addEventListener("beforeunload", handler);
  return handler;
}
