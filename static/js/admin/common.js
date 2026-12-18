/** Building blocks shared by the admin pages (pages/admin_settings.js and pages/admin_users.js). */

import { ApiError, loginRedirect } from "../lib/api.js";
import { h, icon } from "../lib/dom.js";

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
  const tab = (name, href, ...label) =>
    h("a", { class: "tabs__tab", href, aria: active === name ? { current: "page" } : null }, ...label);
  const actions = h("div", { class: "tabbar__actions" });
  const el = h(
    "div",
    { class: "tabbar" },
    h(
      "nav",
      { class: "tabs tabbar__tabs", aria: { label: "Admin sections" } },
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
