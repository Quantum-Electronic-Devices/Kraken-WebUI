/**
 * The service settings page (templates/web/admin_settings.html), admins only.
 *
 * The sections are generated from the fields of `GET settings/`, grouped by their `group`. Changes are staged in the
 * form and sent with "Save changes" as one `PATCH` of the changed fields only; the response (the new `GET` body)
 * replaces the form. "Test connection" tests the unsaved values of its section without storing them.
 */

import { ApiError, getJSON, sendJSON } from "../lib/api.js";
import { clear, h } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";
import { adminTabs, errorAlert, guardUnload, handleAuthError, setAlert } from "../admin/common.js";
import { changedValues, sectionsOf, sourceLegend } from "../admin/fields.js";
import { buildSection, startupPanel } from "../admin/sections.js";

/** "Last changed 2026-12-02 13:50 by pbaus" */
export function lastChanged(body) {
  if (!body.updated_at) {
    return "Not changed here yet";
  }
  return `Last changed ${formatDateTime(body.updated_at)}${body.updated_by ? ` by ${body.updated_by}` : ""}`;
}

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
export async function mount(
  root,
  { fetchFn = globalThis.fetch, location = globalThis.location, document: doc = globalThis.document, window: win = globalThis.window } = {},
) {
  const { settingsUrl, testUrl } = root.dataset;
  clear(root).append(h("p", { class: "muted" }, "Loading …"));
  let body;
  try {
    body = await getJSON(settingsUrl, { fetchFn });
  } catch (error) {
    if (!handleAuthError(error, location)) {
      clear(root).append(errorAlert(error.message));
    }
    return null;
  }

  const tabs = adminTabs({
    active: "settings",
    settingsUrl: root.dataset.settingsPageUrl,
    usersUrl: root.dataset.usersPageUrl,
    userCount: root.dataset.userCount,
  });
  const meta = h("span", { class: "admin-meta" });
  const status = h("span", { class: "admin-status", role: "status" });
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, meta, saveButton);
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const grid = h("div", { class: "admin-grid" });
  const startupSlot = h("div", {});
  const state = { body, sections: [], tabs, alert, status, saveButton };

  const allControls = () => state.sections.flatMap((section) => section.controls);
  const render = (data) => {
    state.body = data;
    meta.textContent = lastChanged(data);
    state.sections = sectionsOf(data.fields).map((section) => buildSection(section, { onTest: test }));
    grid.replaceChildren(...state.sections.map((section) => section.el));
    startupSlot.replaceChildren(startupPanel(data.environment_only));
  };
  const resetMessages = () => {
    setAlert(alert, null);
    status.textContent = "";
    for (const control of allControls()) {
      control.showErrors([]);
    }
  };
  /** Show the errors of a 422 response under the fields. Errors of unknown fields go to the alert. */
  const showFieldErrors = (error) => {
    const unknown = [];
    for (const [name, messages] of Object.entries(error.details ?? {})) {
      const control = allControls().find((item) => item.name === name);
      if (control) {
        control.showErrors(messages);
      } else {
        unknown.push(`${name}: ${messages.join(" ")}`);
      }
    }
    setAlert(alert, unknown.length ? `${error.message} ${unknown.join(" ")}` : error.message);
  };
  const handleError = (error) => {
    if (handleAuthError(error, location)) {
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      showFieldErrors(error);
    } else {
      setAlert(alert, error.message);
    }
  };

  async function save() {
    resetMessages();
    const changes = changedValues(allControls());
    if (Object.keys(changes).length === 0) {
      status.textContent = "No changes to save";
      return null;
    }
    saveButton.disabled = true;
    let saved = null;
    try {
      saved = await sendJSON(settingsUrl, "PATCH", changes, { fetchFn, doc });
    } catch (error) {
      handleError(error);
    }
    saveButton.disabled = false;
    if (saved) {
      render(saved);
      status.textContent = "Saved";
    }
    return saved;
  }

  async function test(section) {
    resetMessages();
    section.setResult(null);
    section.setTesting(true);
    let result = null;
    try {
      result = await sendJSON(testUrl, "POST", { target: section.group, overrides: changedValues(section.controls) }, { fetchFn, doc });
      section.setResult(result);
    } catch (error) {
      handleError(error);
    }
    section.setTesting(false);
    return result;
  }

  saveButton.addEventListener("click", save);
  render(body);
  clear(root).append(tabs.el, alert, sourceLegend(), grid, startupSlot);
  const hasChanges = () => Object.keys(changedValues(allControls())).length > 0;
  Object.assign(state, { save, test, hasChanges, unloadHandler: guardUnload(win, hasChanges) });
  return state;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-settings");
  return root ? mount(root) : null;
}

autoMount();
