/**
 * The rows of the table of the users page (pages/admin_users.js): one per user, and below it the refusal of a change,
 * the box of a role conflict and the open edit or password form.
 */

import { errorAlert, h } from "../lib/dom.js";
import { canChangeOwnRole, detailRow, roleConflictBox, userRow } from "./users.js";

export class UserRows {
  /** `page` is the UsersPage with the users to show. */
  constructor(page) {
    this.page = page;
    this.tbody = h("tbody", {});
  }

  /** The row of a user and the rows below it. */
  rowsOf(user) {
    const { page } = this;
    const { roles, requests, currentUserId } = page;
    const isSelf = user.id === currentUserId;
    const staged = roles.staged.get(user.id);
    const news = roles.news.get(user.id);
    const rows = [
      userRow(user, {
        staged,
        updatedBy: news && staged === undefined ? news.by : null,
        isSelf,
        roleLocked: isSelf && !canChangeOwnRole(page.users, currentUserId),
        onRole: (role) => roles.stage(user, role),
        onEdit: () => page.openEdit(user),
        onPassword: () => page.openPassword(user),
        onActive: (active) => requests.setActive(user, active),
        onDelete: () => requests.remove(user),
      }),
    ];
    if (page.errors.has(user.id)) {
      rows.push(detailRow(user, errorAlert(page.errors.get(user.id))));
    }
    if (news && staged !== undefined && roles.conflicts.has(user.id)) {
      const box = roleConflictBox(
        { mine: staged, theirs: user.role, by: news.by, at: news.at },
        { onKeepMine: () => roles.keepMine(user.id), onUseTheirs: () => roles.useTheirs(user.id) },
      );
      rows.push(detailRow(user, box));
    }
    if (page.editFor === user.id) {
      const edit = page.editOf(user);
      rows.push(detailRow(user, edit.form.el, edit.box));
    }
    if (page.passwordFor === user.id) {
      rows.push(detailRow(user, page.passwordOf(user).form.el));
    }
    return rows;
  }

  /** Build the rows again. Keeps the focus, e.g. while typing in a form when a change arrives. */
  render() {
    const { tbody } = this;
    const { doc } = this.page.deps;
    const active = doc?.activeElement;
    const selection = active?.tagName === "INPUT" ? [active.selectionStart, active.selectionEnd] : null;
    tbody.replaceChildren(...this.page.users.flatMap((user) => this.rowsOf(user)));
    if (active && active !== doc.activeElement) {
      const target = tbody.contains(active) ? active : active.id ? doc.getElementById(active.id) : null;
      target?.focus();
      if (target === active && selection) {
        try {
          active.setSelectionRange(...selection);
        } catch {
          // e.g. an email input has no selection
        }
      }
    }
  }
}
