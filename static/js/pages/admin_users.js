/**
 * The users and roles page (templates/web/admin_users.html), admins only.
 *
 * Role changes are staged and saved with "Save changes". Creating a user, changing the username, name and email of a
 * user, setting a password, (de)activating and deleting act immediately. Refusals of the server (e.g. demoting the last
 * admin, 409) are shown on the row of the user.
 *
 * The page follows the stream "users" of the WebSocket: the users saved elsewhere, e.g. by another admin or by a user
 * on the profile page, and the times of their last sign-in. The rows are updated in place; what the admin is changing
 * is merged with the new version.
 *
 * This module builds the page and connects its parts: the staged roles (admin/role_changes.js), the open edit form
 * (admin/user_edit.js), the requests (admin/user_requests.js), the rows of the table (admin/user_rows.js) and the
 * building blocks (admin/users.js).
 */

import { getJSON, handleAuthError } from "../lib/api.js";
import { confirmDialog } from "../lib/confirm_dialog.js";
import { mergeBanner, statusSetter } from "../lib/conflicts.js";
import { clear, errorAlert, h } from "../lib/dom.js";
import { plural } from "../lib/format.js";
import { followConnection, lastChange, newerChange, readLast, showLive, showRendered } from "../lib/live_line.js";
import { guardUnload } from "../lib/page.js";
import { naturalCompare } from "../lib/sort.js";
import { sharedSocket } from "../lib/socket.js";
import { adminTabs } from "../admin/common.js";
import { RoleChanges } from "../admin/role_changes.js";
import { UserEdit } from "../admin/user_edit.js";
import { UserRequests } from "../admin/user_requests.js";
import { UserRows } from "../admin/user_rows.js";
import { createPanel, passwordForm, roleCards, singleAdminNotice } from "../admin/users.js";

/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT =
  "Changes saved elsewhere, e.g. by another admin or on the profile page, are shown here at once.";

class UsersPage {
  /** `users` are the users of the API; `root` is the mount element with the URLs. */
  constructor(root, users, deps) {
    Object.assign(this, { root, users, deps });
    this.usersUrl = root.dataset.usersUrl;
    this.currentUserId = root.dataset.currentUserId; // the UUID of the signed-in admin, like the ids of the users
    /** The refusals shown on the rows: id -> message. */
    this.errors = new Map();
    // The id of the user whose edit or password form is open, and the open form, kept while the rows are built again
    this.editFor = null;
    this.edit = null;
    this.passwordFor = null;
    this.password = null;
    this.live = { live: true };
    this.liveEl = root.ownerDocument.getElementById("live-line");
    showRendered(this.liveEl);
    // The last change the server rendered the line with
    this.last = readLast(this.liveEl);
    this.build();
  }

  // ---- DOM ----

  build() {
    const { root, deps } = this;
    this.tabs = adminTabs({
      active: "users",
      settingsUrl: root.dataset.settingsPageUrl,
      backupUrl: root.dataset.backupPageUrl,
      usersUrl: root.dataset.usersPageUrl,
      userCount: this.users.length,
    });
    this.unsaved = h("span", { class: "admin-unsaved", role: "status" });
    this.status = h("span", { class: "admin-status", role: "status" });
    // A confirmation such as "alice saved" fades away, see statusSetter
    this.setStatus = statusSetter(this.status, "admin-status");
    this.saveButton = h(
      "button",
      { type: "button", class: "button button--primary admin-save", on: { click: () => this.roles.save() } },
      "Save changes",
    );
    this.tabs.actions.append(this.status, this.unsaved, this.saveButton);
    this.noticeSlot = h("div", { class: "admin-notice-slot" });
    this.mergeNote = mergeBanner("admin", { onReview: () => this.review(), onDiscard: () => this.discard() });
    this.banner = this.mergeNote.el;
    this.roles = new RoleChanges(this);
    this.requests = new UserRequests(this);
    this.rows = new UserRows(this);
    this.panel = createPanel({
      onCreate: (data) => this.requests.create(data),
      mailConfigured: root.dataset.mailConfigured === "true",
      doc: deps.doc,
    });
    this.render();
  }

  render() {
    if (this.edit && this.edit.id !== this.editFor) {
      this.edit = null;
      this.banner.hidden ||= this.roles.conflicts.size === 0;
    }
    if (this.password && this.password.id !== this.passwordFor) {
      this.password = null;
    }
    this.rows.render();
    this.updateCounts();
    this.refreshConflicts();
  }

  updateCounts() {
    const { staged, conflicts } = this.roles;
    this.unsaved.textContent = staged.size ? plural(staged.size, "unsaved change") : "";
    // A role both changed blocks saving until the admin keeps theirs or mine
    this.saveButton.disabled = staged.size === 0 || conflicts.size > 0;
    this.tabs.setCount(this.users.length);
    this.noticeSlot.replaceChildren(...[singleAdminNotice(this.users, this.currentUserId)].filter(Boolean));
  }

  // ---- Users ----

  userUrl(id) {
    return `${this.usersUrl}${id}/`;
  }

  /** The user with `id` as shown, or undefined. */
  user(id) {
    return this.users.find((item) => item.id === id);
  }

  sortUsers() {
    this.users.sort((a, b) => naturalCompare(a.username, b.username));
  }

  replaceUser(user) {
    this.users = this.users.map((item) => (item.id === user.id ? user : item));
  }

  // ---- Forms ----

  /** The open edit form of a user. */
  editOf(user) {
    if (this.edit?.id !== user.id) {
      this.edit = new UserEdit(this, user);
    }
    return this.edit;
  }

  /** The open password form of a user. */
  passwordOf(user) {
    if (this.password?.id !== user.id) {
      const form = passwordForm(user, {
        onSubmit: (password) => this.requests.setPassword(user, password),
        onCancel: () => this.openPassword(null),
      });
      this.password = { id: user.id, form };
    }
    return this.password;
  }

  openEdit(user) {
    this.editFor = user ? user.id : null;
    this.passwordFor = null;
    this.render();
    this.rows.tbody.querySelector(".admin-edit input")?.focus();
  }

  openPassword(user) {
    this.passwordFor = user ? user.id : null;
    this.editFor = null;
    this.render();
    this.rows.tbody.querySelector(".admin-password input")?.focus();
  }

  // ---- Conflicts ----

  /** The number of conflicts of the edit form and of the staged roles. */
  get conflictCount() {
    return (this.edit?.conflicts.size ?? 0) + this.roles.conflicts.size;
  }

  /** Update the banner and the edit form after a change: its "Save" is disabled while conflicts are unresolved. */
  refreshConflicts() {
    const { edit } = this;
    if (edit) {
      edit.form.button.disabled = edit.conflicts.size > 0;
    }
    this.mergeNote.setConflicts(this.conflictCount);
  }

  /** "Review conflicts": focus the first one. */
  review() {
    const name = this.edit?.conflicts.keys().next().value;
    // The first button of the box of a role, in the order of the rows
    (name ? this.edit.form.inputs[name] : this.rows.tbody.querySelector(".admin-role-conflict button")).focus();
  }

  /** Show the new username, name and email in the edit form instead of the edits, and the roles of the conflicts. */
  discard() {
    this.edit?.discard();
    const ids = [...this.roles.conflicts];
    for (const id of ids) {
      this.roles.unstage(id);
    }
    this.banner.hidden = true;
    if (ids.length) {
      this.render();
    }
  }

  // ---- Live updates ----

  /** Show the users saved elsewhere, see the module docstring. */
  merge(next) {
    const noted = this.roles.noteChanges(next);
    const ids = new Set(next.map((user) => user.id));
    for (const user of this.users.filter((item) => !ids.has(item.id))) {
      this.roles.unstage(user.id);
      this.errors.delete(user.id);
      if (this.editFor === user.id || this.passwordFor === user.id) {
        this.setStatus(`${user.username} was deleted meanwhile`);
        this.editFor = this.editFor === user.id ? null : this.editFor;
        this.passwordFor = this.passwordFor === user.id ? null : this.passwordFor;
      }
    }
    this.users = next;
    this.roles.merge(next, noted);
    const edited = next.find((user) => user.id === this.edit?.id);
    if (edited) {
      this.edit.merge(edited);
    }
    this.render();
  }

  /** Show the connection and the last change on the "Live" line. */
  showLine() {
    if (this.liveEl) {
      showLive(this.liveEl, this.live, this.last, LIVE_HINT);
    }
  }

  /** Follow the users (the stream "users") and the connection of the WebSocket. */
  follow(socket) {
    followConnection(socket, this.deps.win, (status) => {
      this.live = status;
      this.showLine();
    });
    socket.subscribe("users", (next) => {
      this.last = newerChange(this.last, lastChange(next));
      this.showLine();
      this.requests.receive(next.users);
    });
  }

  /** Whether leaving the page would lose staged roles. */
  hasChanges() {
    return this.roles.staged.size > 0;
  }

  /** Follow the changes of the users and guard the staged roles when the page is left. */
  start() {
    const { socket, win } = this.deps;
    if (socket) {
      this.follow(socket);
    }
    this.unloadHandler = guardUnload(win, () => this.hasChanges());
  }
}

/** Load and render the page. Returns the UsersPage (for tests) or null if loading failed. */
export async function mount(
  root,
  {
    fetchFn = globalThis.fetch,
    location = globalThis.location,
    confirmDelete = (content) => confirmDialog({ ...content, doc }),
    document: doc = globalThis.document,
    window: win = globalThis.window,
    socket = sharedSocket(root.ownerDocument),
    now = () => new Date(),
  } = {},
) {
  clear(root).append(h("p", { class: "muted" }, "Loading …"));
  let users;
  try {
    users = await getJSON(root.dataset.usersUrl, { fetchFn });
  } catch (error) {
    if (!handleAuthError(error, location)) {
      clear(root).append(errorAlert(error.message));
    }
    return null;
  }
  const page = new UsersPage(root, users, { fetchFn, location, confirmDelete, doc, win, socket, now });
  const { tabs, banner, rows, noticeSlot, panel } = page;
  clear(root).append(
    tabs.el,
    h(
      "div",
      { class: "split" },
      h(
        "section",
        { class: "split__main admin-users-main", aria: { label: "Users" } },
        banner,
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
            rows.tbody,
          ),
        ),
        noticeSlot,
      ),
      panel.el,
    ),
  );
  page.start();
  return page;
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-users");
  return root ? mount(root) : null;
}

autoMount();
