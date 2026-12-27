/** Building blocks shared by the admin pages (pages/admin_settings.js, admin_backup.js and admin_users.js). */

import { h } from "../lib/dom.js";

/**
 * The line of the error messages below a control, hidden while there are none: {el, show(control, messages)}. `show`
 * also marks the control as invalid for screen readers.
 */
export function errorsSlot() {
  const el = h("span", { class: "field__error", hidden: true });
  const show = (control, messages) => {
    el.hidden = messages.length === 0;
    el.textContent = messages.join(" ");
    control.setAttribute("aria-invalid", messages.length ? "true" : "false");
  };
  return { el, show };
}

/**
 * The tab row of the admin pages with an action area at its right end. `active` is the tab of the page ("settings",
 * "backup" or "users"), `dataset` that of its mount element with the URLs of the pages (web/admin_page.html) and
 * `userCount` the number of users, if the page knows it better.
 *
 * Returns {el, actions, setCount}: `actions` is the container of the page's save controls, `setCount(n)` updates the
 * number of users shown on the "Users and roles" tab.
 */
export function adminTabs(active, dataset, userCount = dataset.userCount) {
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
      tab("settings", dataset.settingsPageUrl, "Service settings"),
      tab("backup", dataset.backupPageUrl, "Backup"),
      tab("users", dataset.usersPageUrl, "Users and roles ", count),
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
