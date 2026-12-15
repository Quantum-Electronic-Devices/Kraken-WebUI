/**
 * The users and roles page (templates/web/admin_users.html), admins only.
 *
 * Role changes are staged: a changed role select is marked and counted, "Save changes" sends one `PATCH` per changed
 * user. Creating a user, changing the name and email of a user, setting a password, (de)activating and deleting act
 * immediately. Refusals of the server
 * (e.g. demoting the last admin, 409) are shown on the row of the user.
 */

import { ApiError, getJSON, sendJSON } from "../lib/api.js";
import { clear, h } from "../lib/dom.js";
import { adminTabs, errorAlert, guardUnload, handleAuthError, plural } from "../admin/common.js";
import {
  createPanel,
  detailRow,
  editForm,
  passwordForm,
  roleCards,
  singleAdminNotice,
  userRow,
} from "../admin/users.js";

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    confirm = globalThis.confirm,
    document: doc = globalThis.document,
    window: win = globalThis.window,
  } = {},
) {
  const { usersUrl } = root.dataset;
  const currentUserId = Number(root.dataset.currentUserId);
  const userUrl = (id) => `${usersUrl}${id}/`;
  clear(root).append(h("p", { class: "muted" }, "Loading …"));
  let users;
  try {
    users = await getJSON(usersUrl, { fetchFn });
  } catch (error) {
    if (!handleAuthError(error, location)) {
      clear(root).append(errorAlert(error.message));
    }
    return null;
  }

  // staged: id -> role, errors: id -> message, passwordFor/editFor: id of the user whose password/edit form is open
  const state = { users, staged: new Map(), errors: new Map(), passwordFor: null, editFor: null };
  const tabs = adminTabs({
    active: "users",
    settingsUrl: root.dataset.settingsPageUrl,
    usersUrl: root.dataset.usersPageUrl,
    userCount: users.length,
  });
  const unsaved = h("span", { class: "admin-unsaved", role: "status" });
  const status = h("span", { class: "admin-status", role: "status" });
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, unsaved, saveButton);
  const tbody = h("tbody", {});
  const noticeSlot = h("div", { class: "admin-notice-slot" });

  const failed = (error) => {
    if (!handleAuthError(error, location)) {
      return error.message;
    }
    return null;
  };
  const replaceUser = (user) => {
    state.users = state.users.map((item) => (item.id === user.id ? user : item));
  };
  const updateCounts = () => {
    unsaved.textContent = state.staged.size ? plural(state.staged.size, "unsaved change") : "";
    saveButton.disabled = state.staged.size === 0;
    tabs.setCount(state.users.length);
    noticeSlot.replaceChildren(...[singleAdminNotice(state.users, currentUserId)].filter(Boolean));
  };

  const render = () => {
    const rows = [];
    for (const user of state.users) {
      rows.push(
        userRow(user, {
          staged: state.staged.get(user.id),
          isSelf: user.id === currentUserId,
          onRole: (role) => stage(user, role),
          onEdit: () => openEdit(user),
          onPassword: () => openPassword(user),
          onActive: (active) => setActive(user, active),
          onDelete: () => remove(user),
        }),
      );
      if (state.errors.has(user.id)) {
        rows.push(detailRow(user, errorAlert(state.errors.get(user.id))));
      }
      if (state.editFor === user.id) {
        const form = editForm(user, { onSubmit: (data) => saveDetails(user, data), onCancel: () => openEdit(null) });
        rows.push(detailRow(user, form.el));
      }
      if (state.passwordFor === user.id) {
        const form = passwordForm(user, {
          onSubmit: (password) => setPassword(user, password),
          onCancel: () => openPassword(null),
        });
        rows.push(detailRow(user, form.el));
      }
    }
    tbody.replaceChildren(...rows);
    updateCounts();
  };
  const startAction = (user) => {
    status.textContent = "";
    state.errors.delete(user.id);
  };

  function stage(user, role) {
    if (role === user.role) {
      state.staged.delete(user.id);
    } else {
      state.staged.set(user.id, role);
    }
    state.errors.delete(user.id);
    render();
  }

  function openPassword(user) {
    state.passwordFor = user ? user.id : null;
    state.editFor = null;
    render();
    tbody.querySelector(".admin-password input")?.focus();
  }

  function openEdit(user) {
    state.editFor = user ? user.id : null;
    state.passwordFor = null;
    render();
    tbody.querySelector(".admin-edit input")?.focus();
  }

  /** Change the name and the email address of a user. Returns null on success or the errors for the form. */
  async function saveDetails(user, data) {
    startAction(user);
    try {
      replaceUser(await sendJSON(userUrl(user.id), "PATCH", data, { fetchFn, doc }));
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      return failed(error) ?? {};
    }
    state.editFor = null;
    render();
    status.textContent = `${user.username} saved`;
    return null;
  }

  /** Set the password of a user. Returns the error messages for the form (empty on success). */
  async function setPassword(user, password) {
    startAction(user);
    try {
      await sendJSON(userUrl(user.id), "PATCH", { password }, { fetchFn, doc });
    } catch (error) {
      if (error instanceof ApiError && error.status === 422 && error.details?.password) {
        return error.details.password;
      }
      const message = failed(error);
      return message === null ? [] : [message];
    }
    state.passwordFor = null;
    render();
    status.textContent = `Password of ${user.username} changed`;
    return [];
  }

  async function setActive(user, active) {
    startAction(user);
    try {
      replaceUser(await sendJSON(userUrl(user.id), "PATCH", { is_active: active }, { fetchFn, doc }));
      status.textContent = `${user.username} ${active ? "reactivated" : "deactivated"}`;
    } catch (error) {
      const message = failed(error);
      if (message !== null) {
        state.errors.set(user.id, message);
      }
    }
    render();
  }

  async function remove(user) {
    if (!confirm(`Delete the user ${user.username}? This cannot be undone.`)) {
      return false;
    }
    startAction(user);
    let removed = false;
    try {
      await sendJSON(userUrl(user.id), "DELETE", undefined, { fetchFn, doc });
      state.users = state.users.filter((item) => item.id !== user.id);
      state.staged.delete(user.id);
      status.textContent = `${user.username} deleted`;
      removed = true;
    } catch (error) {
      const message = failed(error);
      if (message !== null) {
        state.errors.set(user.id, message);
      }
    }
    render();
    return removed;
  }

  async function save() {
    status.textContent = "";
    saveButton.disabled = true;
    let saved = 0;
    for (const [id, role] of [...state.staged]) {
      try {
        replaceUser(await sendJSON(userUrl(id), "PATCH", { role }, { fetchFn, doc }));
        state.staged.delete(id);
        state.errors.delete(id);
        saved += 1;
      } catch (error) {
        const message = failed(error);
        if (message === null) {
          break;
        }
        state.errors.set(id, message);
      }
    }
    render();
    if (saved) {
      status.textContent = `${plural(saved, "role")} saved`;
    }
    return saved;
  }

  async function create(data) {
    status.textContent = "";
    let user;
    try {
      user = await sendJSON(usersUrl, "POST", data, { fetchFn, doc });
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      if (error instanceof ApiError && error.status === 409) {
        return { username: [error.message] };
      }
      return failed(error) ?? {};
    }
    state.users = [...state.users, user].sort((a, b) => a.username.localeCompare(b.username));
    render();
    return null;
  }

  saveButton.addEventListener("click", save);
  const panel = createPanel({ onCreate: create });
  render();
  clear(root).append(
    tabs.el,
    h(
      "div",
      { class: "split" },
      h(
        "section",
        { class: "split__main", aria: { label: "Users" } },
        roleCards(),
        h(
          "div",
          { class: "card card--flush" },
          h(
            "table",
            { class: "table admin-users" },
            h(
              "thead",
              {},
              h(
                "tr",
                {},
                h("th", { scope: "col" }, "User"),
                h("th", { scope: "col" }, "Email"),
                h("th", { scope: "col" }, "Role"),
                h("th", { scope: "col" }, "Active"),
                h("th", { scope: "col" }, "Last sign-in"),
                h("th", { scope: "col" }, h("span", { class: "visually-hidden" }, "Actions")),
              ),
            ),
            tbody,
          ),
        ),
        noticeSlot,
      ),
      panel.el,
    ),
  );
  const hasChanges = () => state.staged.size > 0;
  Object.assign(state, {
    save,
    create,
    stage,
    setActive,
    setPassword,
    remove,
    openPassword,
    openEdit,
    saveDetails,
    panel,
    tbody,
    status,
    unsaved,
    saveButton,
    tabs,
    hasChanges,
    unloadHandler: guardUnload(win, hasChanges),
  });
  return state;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-users");
  return root ? mount(root) : null;
}

autoMount();
