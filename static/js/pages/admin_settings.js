/**
 * The service settings page (templates/web/admin_settings.html), admins only.
 *
 * The sections are generated from the fields of `GET settings/`, grouped by their `group`. Changes are staged in the
 * form and sent with "Save changes" as one `PATCH` of the changed fields only; the response (the new `GET` body)
 * replaces the form. "Test connection" tests the unsaved values of its section without storing them.
 *
 * The "Live" line under the title (lib/live_line.js) shows when and by whom the settings were last changed. It follows
 * the stream "settings" of the WebSocket: when another admin saves, the form is reloaded, unless it has unsaved changes;
 * then they are kept and a note says who changed the settings meanwhile.
 */

import { ApiError, getJSON, sendJSON } from "../lib/api.js";
import { clear, h } from "../lib/dom.js";
import { newerChange, readLast, showLive } from "../lib/live_line.js";
import { sharedSocket } from "../lib/socket.js";
import { adminTabs, errorAlert, guardUnload, handleAuthError, setAlert } from "../admin/common.js";
import { changedValues, sectionsOf, sourceLegend } from "../admin/fields.js";
import { buildSection, startupPanel } from "../admin/sections.js";

/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT = "Changes saved by other admins are shown here as soon as they are saved.";
/** The reason shown while the WebSocket is disconnected. */
export const LOST_REASON = "The connection to the server was lost, reconnecting …";

/** The last change (lib/live_line.js) of `{updated_at, updated_by}`, or null. */
export function lastChange(body) {
  return body.updated_at ? { at: body.updated_at, user: body.updated_by ?? null, outside: false } : null;
}

/** The note shown when another admin saved while the form has unsaved changes. */
export function changedMeanwhile(change) {
  return `The settings were changed${change.updated_by ? ` by ${change.updated_by}` : ""} meanwhile. Saving overwrites only the fields you changed; reload the page to see the other changes.`;
}

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
export async function mount(
  root,
  { fetchFn = globalThis.fetch, location = globalThis.location, document: doc = globalThis.document, window: win = globalThis.window, socket = sharedSocket(root.ownerDocument) } = {},
) {
  const { settingsUrl, testUrl } = root.dataset;
  // The "Live" line under the title, rendered by the server with the current state (components/live_line.html)
  let liveEl = root.ownerDocument.getElementById("live-line");
  if (!liveEl) {
    liveEl = h("p", { id: "live-line", class: "live-line status-dot status-dot--ok", role: "status" }, "Live");
    root.ownerDocument.querySelector(".page-head h1")?.after(liveEl);
  }
  const live = { status: { live: true }, last: readLast(liveEl) };
  const updateLive = () => showLive(liveEl, live.status, live.last, LIVE_HINT);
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

  const tabs = adminTabs({ active: "settings", settingsUrl: root.dataset.settingsPageUrl, usersUrl: root.dataset.usersPageUrl, userCount: root.dataset.userCount });
  const status = h("span", { class: "admin-status", role: "status" });
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, saveButton);
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const grid = h("div", { class: "admin-grid" });
  const startupSlot = h("div", {});
  const state = { body, sections: [], tabs, alert, status, saveButton };

  const allControls = () => state.sections.flatMap((section) => section.controls);
  const render = (data) => {
    state.body = data;
    live.last = newerChange(live.last, lastChange(data));
    updateLive();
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
  if (socket) {
    follow(socket);
  }
  return state;

  /** Follow the changes of other admins (the stream "settings") and the connection of the WebSocket. */
  function follow(liveSocket) {
    let leaving = false;
    win?.addEventListener("beforeunload", () => (leaving = true));
    liveSocket.onState((connection) => {
      // The socket is closed when the page is left: that is no lost connection (see pages/header.js)
      if (leaving && connection === "lost") {
        return;
      }
      live.status = connection === "open" ? { live: true } : { live: false, reason: LOST_REASON };
      updateLive();
    });
    liveSocket.subscribe("settings", async (change) => {
      if (!change.updated_at || change.updated_at === state.body.updated_at) {
        return; // this page saved it, or nothing changed
      }
      live.last = newerChange(live.last, lastChange(change));
      updateLive();
      if (hasChanges()) {
        status.textContent = changedMeanwhile(change);
        return;
      }
      try {
        render(await getJSON(settingsUrl, { fetchFn }));
      } catch (error) {
        handleError(error);
      }
    });
  }
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-settings");
  return root ? mount(root) : null;
}

autoMount();
