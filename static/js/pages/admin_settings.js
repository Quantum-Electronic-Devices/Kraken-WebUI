/**
 * The service settings page (templates/web/admin_settings.html), admins only.
 *
 * The sections are generated from the fields of `GET settings/`, grouped by their `group`. Changes are staged in the
 * form and sent with "Save changes" as one `PATCH` of the changed fields only; the response (the new `GET` body)
 * replaces the form. "Test connection" tests the unsaved values of its section without storing them, and "Send test
 * email" sends an email to the admin's own address with the unsaved values of the SMTP server.
 *
 * The "Live" line under the title (lib/live_line.js) shows when and by whom the settings were last changed. It follows
 * the stream "settings" of the WebSocket: when another admin saves, the newer settings are merged into the form like
 * in the configuration editor (config/merge.js). Fields the user did not touch take the new value, fields only the user
 * changed keep theirs, and fields both changed to different values are conflicts: the user picks "Use theirs" or
 * "Keep mine" for each before saving. Passwords are not sent to the page, so a changed password cannot be compared:
 * an applied one is kept.
 */

import { ApiError, getJSON, sendJSON } from "../lib/api.js";
import { clear, h } from "../lib/dom.js";
import { newerChange, readLast, showLive } from "../lib/live_line.js";
import { sharedSocket } from "../lib/socket.js";
import { adminTabs, errorAlert, guardUnload, handleAuthError, plural, setAlert } from "../admin/common.js";
import { changedValues, displayText, sectionsOf, sourceLegend } from "../admin/fields.js";
import { NO_CHANGES, bannerSummary, displayValue, threeWay } from "../config/merge.js";
import { clockTime } from "../config/stream.js";
import { buildSection, startupPanel } from "../admin/sections.js";

/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT = "Changes saved by other admins are shown here as soon as they are saved.";
/** The reason shown while the WebSocket is disconnected. */
export const LOST_REASON = "The connection to the server was lost, reconnecting …";

/** The last change (lib/live_line.js) of `{updated_at, updated_by}`, or null. */
export function lastChange(body) {
  return body.updated_at ? { at: body.updated_at, user: body.updated_by ?? null, outside: false } : null;
}

/** Who changed the settings, for the banner and the conflicts. */
export const SOMEONE = "another admin";

/** The values that can be merged, as the texts of their inputs: {name: text}. Passwords and locked fields cannot. */
export function mergeableValues(fields) {
  return Object.fromEntries(
    fields.filter((field) => !field.is_secret && !field.locked).map((field) => [field.name, displayText(field.value)]),
  );
}

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    document: doc = globalThis.document,
    window: win = globalThis.window,
    socket = sharedSocket(root.ownerDocument),
  } = {},
) {
  const { settingsUrl, testUrl, testEmailUrl } = root.dataset;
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

  const tabs = adminTabs({
    active: "settings",
    settingsUrl: root.dataset.settingsPageUrl,
    usersUrl: root.dataset.usersPageUrl,
    userCount: root.dataset.userCount,
  });
  const status = h("span", { class: "admin-status", role: "status" });
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, saveButton);
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const banner = h("div", { class: "alert alert--warning admin-banner", role: "alert", hidden: true });
  const grid = h("div", { class: "admin-grid" });
  const startupSlot = h("div", {});
  // conflicts: field name -> {value: the text of theirs, name: who set it, box}
  const state = { body, sections: [], tabs, alert, banner, status, saveButton, conflicts: new Map(), saving: false };

  const allControls = () => state.sections.flatMap((section) => section.controls);
  /** The text next to the save button; `kind` "warning" instead of the green of "Saved". */
  const setStatus = (text, kind = null) => {
    status.textContent = text;
    status.className = ["admin-status", kind ? `admin-status--${kind}` : null].filter(Boolean).join(" ");
  };
  const controlOf = (name) => allControls().find((control) => control.name === name);
  const render = (data) => {
    state.body = data;
    state.conflicts.clear();
    banner.hidden = true;
    live.last = newerChange(live.last, lastChange(data));
    updateLive();
    state.sections = sectionsOf(data.fields).map((section) =>
      buildSection(section, { onTest: test, onTestEmail: (item) => test(item, "email") }),
    );
    grid.replaceChildren(...state.sections.map((section) => section.el));
    startupSlot.replaceChildren(startupPanel(data.environment_only));
    refresh();
  };
  /** Save is disabled while conflicts are unresolved. */
  const refresh = () => {
    const count = state.conflicts.size;
    saveButton.disabled = state.saving || count > 0;
    if (count) {
      setStatus(`Resolve ${plural(count, "conflict")} to save`, "warning");
    } else if (status.classList.contains("admin-status--warning")) {
      setStatus("");
    }
    reviewButton.hidden = count === 0;
    dismissButton.hidden = count > 0;
  };
  const resolve = (name) => {
    state.conflicts.get(name)?.box.remove();
    controlOf(name)?.el.classList.remove("admin-conflict");
    state.conflicts.delete(name);
    // The banner was about the conflicts: it goes with the last one
    banner.hidden ||= state.conflicts.size === 0;
    refresh();
  };
  /** Show the value of the other version below the control of a field both changed. */
  const showConflict = (name, value, who) => {
    const control = controlOf(name);
    const box = h(
      "div",
      { class: "admin-theirs" },
      h("strong", { class: "admin-theirs__who" }, `${who} set`),
      h("code", { class: "admin-theirs__value" }, value === "" ? "none (the default)" : displayValue(value)),
      h(
        "span",
        { class: "admin-theirs__actions" },
        h(
          "button",
          {
            type: "button",
            class: "button button--small admin-use-theirs",
            on: { click: () => (control.reset(), resolve(name)) },
          },
          "Use theirs",
        ),
        h(
          "button",
          { type: "button", class: "button button--small admin-keep-mine", on: { click: () => resolve(name) } },
          "Keep mine",
        ),
      ),
    );
    control.el.classList.add("admin-conflict");
    control.el.append(box);
    state.conflicts.set(name, { value, name: who, box });
  };

  /**
   * Merge newer settings saved by another admin (`change`: {updated_at, updated_by}) into the form: the form is built
   * from them, and the edits are put back where they are kept or conflict.
   */
  const merge = (theirs, change) => {
    const who = change.updated_by ?? SOMEONE;
    const base = mergeableValues(state.body.fields);
    const theirsValues = mergeableValues(theirs.fields);
    const edited = allControls().filter((control) => control.changed());
    const mine = {
      ...base,
      ...Object.fromEntries(
        edited.filter((control) => control.name in base).map((control) => [control.name, control.snapshot()]),
      ),
    };
    const result = threeWay(base, theirsValues, mine);
    // Unresolved conflicts whose value was not changed again stay conflicts
    const open = [...state.conflicts.entries()].filter(
      ([name]) => result.keep.includes(name) && mine[name] !== theirsValues[name],
    );
    const snapshots = new Map(edited.map((control) => [control.name, control.snapshot()]));
    render(theirs);
    for (const [name, snapshot] of snapshots) {
      // Kept, conflicting and secret edits; fields both changed alike are now unchanged
      if (!result.same.includes(name)) {
        controlOf(name)?.restore(snapshot);
      }
    }
    for (const name of result.take) {
      controlOf(name)?.markUpdated(change.updated_by);
    }
    for (const name of result.conflicts) {
      showConflict(name, theirsValues[name], who);
    }
    for (const [name, conflict] of open) {
      showConflict(name, conflict.value, conflict.name);
    }
    if (!result.dirty) {
      // Who changed what and when is in the live line; an earlier "Saved" no longer applies
      setStatus("");
    } else {
      const at = clockTime(change.updated_at);
      banner.hidden = false;
      banner.replaceChildren(
        h(
          "div",
          { class: "admin-banner__body" },
          h(
            "strong",
            {},
            `${who.charAt(0).toUpperCase()}${who.slice(1)} changed the settings at ${at} while you were editing.`,
          ),
          " ",
          bannerSummary(who, { conflicts: state.conflicts.size, taken: result.take.length }),
        ),
        h("div", { class: "admin-banner__actions" }, reviewButton, discardButton, dismissButton),
      );
    }
    refresh();
  };
  const reviewButton = h(
    "button",
    {
      type: "button",
      class: "button button--small admin-review",
      on: { click: () => controlOf(state.conflicts.keys().next().value).control.focus() },
    },
    "Review conflicts",
  );
  const discardButton = h(
    "button",
    { type: "button", class: "button button--small admin-discard", on: { click: () => render(state.body) } },
    "Discard mine, load theirs",
  );
  const dismissButton = h(
    "button",
    { type: "button", class: "button button--small admin-dismiss", on: { click: () => (banner.hidden = true) } },
    "Dismiss",
  );
  const resetMessages = () => {
    setAlert(alert, null);
    setStatus("");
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
      setStatus(NO_CHANGES);
      return null;
    }
    state.saving = true;
    refresh();
    let saved = null;
    try {
      saved = await sendJSON(settingsUrl, "PATCH", changes, { fetchFn, doc });
    } catch (error) {
      handleError(error);
    }
    state.saving = false;
    refresh();
    if (saved) {
      render(saved);
      setStatus("Saved");
    }
    return saved;
  }

  /** Test the connection of a section (`kind` "test"), or send a test email with its settings ("email"). */
  async function test(section, kind = "test") {
    resetMessages();
    section.setResult(null);
    section.setTesting(true, kind);
    const overrides = changedValues(section.controls);
    let result = null;
    try {
      result =
        kind === "email"
          ? await sendJSON(testEmailUrl, "POST", { overrides }, { fetchFn, doc })
          : await sendJSON(testUrl, "POST", { target: section.group, overrides }, { fetchFn, doc });
      section.setResult(result);
    } catch (error) {
      handleError(error);
    }
    section.setTesting(false);
    return result;
  }

  saveButton.addEventListener("click", save);
  render(body);
  clear(root).append(tabs.el, banner, alert, sourceLegend(), grid, startupSlot);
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
      // This page saved it (the response replaces the form), or nothing changed
      if (state.saving || !change.updated_at || change.updated_at === state.body.updated_at) {
        return;
      }
      live.last = newerChange(live.last, lastChange(change));
      updateLive();
      let theirs;
      try {
        theirs = await getJSON(settingsUrl, { fetchFn });
      } catch (error) {
        handleError(error);
        return;
      }
      if (theirs.updated_at !== state.body.updated_at) {
        merge(theirs, theirs);
      }
    });
  }
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-settings");
  return root ? mount(root) : null;
}

autoMount();
