/**
 * The roles the admin changes on the users page (pages/admin_users.js). They are staged: a changed role select is
 * marked and counted, "Save changes" sends one `PATCH` per changed user.
 *
 * The own role can be changed while another active admin is left. Demoting the own account cannot be undone from the
 * page, so "Save changes" first asks for the password in a dialog (lib/password_dialog.js) and saves the own role last,
 * with the password; a wrong one is shown in the dialog. Once saved, the user is no admin anymore: the page goes to the
 * start page (`data-home-url`) instead of being reloaded into the "No access" page by the header (pages/header.js), see
 * `data-leaving` on the body.
 *
 * A role someone else changed while the page is open is shown at once. An untouched role select takes it and is
 * tagged "updated by bob" until the admin picks a role for that user. A staged role that equals the new one is dropped.
 * One that differs from it is a conflict: the box below the row shows both ("Yours: Admin · bob's: Editor") with "Keep
 * mine" and "Use bob's", the banner tells that the user was changed, and "Save changes" waits until the admin picks one
 * (or a role again, or discards it). "Keep mine" saves the staged role based on the new version. Who changed the role
 * and when are those of the user (`role_changed_by` and `role_changed_at`, see service.users.user_dict), also if
 * several changes arrive together; "someone else" and the time the page noticed it if the user does not tell.
 *
 * A staged role is saved based on the `revision` of the user it was staged on or last resolved on (`If-Match`). If the
 * user was changed since without the stream telling (e.g. while it was disconnected), the server refuses it with 412
 * and the current user. If the role was not changed, the role is saved again based on the new version; if it was
 * changed to the staged one, nothing is left to save; otherwise the staged role is a conflict like above.
 */

import { ApiError, ifMatch } from "../lib/api.js";
import { clockTime, isStale } from "../lib/conflicts.js";
import { plural } from "../lib/format.js";
import { passwordDialog } from "../lib/password_dialog.js";
import { staleUser } from "./user_requests.js";
import { canChangeOwnRole, SOMEONE_ELSE } from "./users.js";

export class RoleChanges {
  /** `page` is the UsersPage: its users, errors, banner and status are updated. */
  constructor(page) {
    this.page = page;
    /** The staged roles: id -> role. */
    this.staged = new Map();
    /** id -> {role, revision} of the user a staged role was staged on. */
    this.bases = new Map();
    /** The ids of the staged roles in conflict. */
    this.conflicts = new Set();
    /** id -> {by, at}: who gave a user another role while the page was open and when, see noteNews(). */
    this.news = new Map();
    /** The errors of the password of the last save of the own role, shown in the dialog. */
    this.passwordErrors = null;
    /**
     * The dialog that asks for the password before the own role is saved. Confirm saves the staged roles with it; an
     * error of the password is shown in the dialog, which stays open; other errors close it and are shown on the rows.
     * Cancel and Esc close it without saving; the staged roles stay.
     */
    this.ownDialog = passwordDialog({
      doc: page.root.ownerDocument,
      onConfirm: async (password) => {
        const saved = await this.save(password);
        return this.passwordErrors ? { passwordErrors: this.passwordErrors } : saved;
      },
    });
  }

  // ---- Staging ----

  stage(user, role) {
    const { page } = this;
    this.news.delete(user.id); // The admin decided again
    if (role === user.role) {
      this.unstage(user.id);
    } else {
      this.staged.set(user.id, role);
      this.setBase(user);
      this.resolve(user.id);
    }
    page.errors.delete(user.id);
    page.render();
  }

  /** The staged role of `user` is based on this version of the user. */
  setBase(user) {
    this.bases.set(user.id, { role: user.role, revision: user.revision });
  }

  /** Forget the staged role of a user; the banner goes with the last conflict. */
  unstage(id) {
    this.staged.delete(id);
    this.bases.delete(id);
    this.resolve(id);
  }

  /** The staged role of a user is no conflict anymore. */
  resolve(id) {
    const { page } = this;
    if (this.conflicts.delete(id)) {
      page.banner.hidden ||= page.conflictCount === 0;
    }
  }

  // ---- Changes of someone else ----

  /**
   * Who gave `user` another role than the one of `shown` (the version on the page) and when: those of the user if it
   * tells a newer change than `shown`, else "someone else" now. Remembered for the tag and the conflict.
   */
  noteNews(shown, user) {
    const known = user.role_changed_by && user.role_changed_at !== shown.role_changed_at;
    const news = {
      by: known ? user.role_changed_by : SOMEONE_ELSE,
      at: clockTime(known ? user.role_changed_at : this.page.deps.now().toISOString()),
    };
    this.news.set(user.id, news);
    return news;
  }

  /**
   * Remember the roles that someone else changed: the users of `next` whose role differs from the one shown, see
   * noteNews(). The changes of the page's own requests are applied before (see UserRequests.flush()), so they are not
   * noted. Returns the changes, [user, news], for merge().
   */
  noteChanges(next) {
    const noted = [];
    for (const user of next) {
      const shown = this.page.user(user.id);
      if (shown && shown.role !== user.role) {
        noted.push([user, this.noteNews(shown, user)]);
      }
    }
    return noted;
  }

  /** Merge the users `next` into the staged roles; `noted` are the changes of noteChanges(). */
  merge(next, noted) {
    const { currentUserId } = this.page;
    for (const [id, role] of [...this.staged]) {
      if (next.find((user) => user.id === id).role === role) {
        this.unstage(id);
      }
    }
    for (const [user, news] of noted) {
      if (this.staged.has(user.id)) {
        this.addConflict(user, news);
      }
    }
    if (!canChangeOwnRole(next, currentUserId)) {
      this.unstage(currentUserId); // The other admins were demoted meanwhile: the own role is locked again
    }
  }

  /** The role of `user` was changed by someone else (`news`) and differs from the staged one: a conflict. */
  addConflict(user, news) {
    const { page } = this;
    this.setBase(user);
    this.conflicts.add(user.id);
    const title = `${user.username} was changed at ${news.at} while you were editing.`;
    page.mergeNote.show(title, news.by, { conflicts: page.conflictCount });
  }

  /**
   * The user of a staged role was changed by someone else, also the role (412 with the current user): the stream
   * missed it, e.g. while it was disconnected.
   */
  mergeStale(user, role) {
    const { page } = this;
    const shown = page.user(user.id);
    page.replaceUser(user);
    if (user.role === role) {
      this.unstage(user.id); // Nothing left to save
      return;
    }
    this.addConflict(user, this.noteNews(shown, user));
  }

  /** "Keep mine" of a role conflict: the staged role stays and is saved based on their version. */
  keepMine(id) {
    this.resolve(id);
    this.page.render();
  }

  /** "Use theirs" of a role conflict: the staged role is dropped. */
  useTheirs(id) {
    this.unstage(id);
    this.page.render();
  }

  // ---- Saving ----

  /** Mark the page as leaving by itself, so that the header does not reload it, see the module docstring. */
  setLeaving(on) {
    const { dataset } = this.page.root.ownerDocument.body;
    if (on) {
      dataset.leaving = "true";
    } else {
      delete dataset.leaving;
    }
  }

  /**
   * Send a staged role based on the version of the user it was staged on, see the module docstring. A 412 of a user
   * whose role was not changed sends it again based on the new version; other errors are thrown.
   */
  async send(id, body) {
    const { page } = this;
    for (;;) {
      const base = this.bases.get(id);
      try {
        return await page.requests.send(page.userUrl(id), "PATCH", body, ifMatch(base.revision));
      } catch (error) {
        const current = isStale(error) ? error.details : null;
        if (current?.role !== base.role) {
          throw error;
        }
        page.replaceUser(current);
        this.bases.set(id, { role: current.role, revision: current.revision });
      }
    }
  }

  /**
   * Save the staged roles, one `PATCH` per user. The own role needs the current `password`: without it, the dialog
   * asks for it and nothing is saved yet. Returns the number of roles saved.
   */
  async save(password = null) {
    const { page, staged } = this;
    const { currentUserId } = page;
    if (this.conflicts.size) {
      return 0;
    }
    const own = staged.get(currentUserId);
    if (own !== undefined && password === null) {
      this.ownDialog.open();
      return 0;
    }
    page.setStatus("");
    page.saveButton.disabled = true;
    this.passwordErrors = null;
    let saved = 0;
    // The own role last: the admin is no longer one afterwards
    const changes = [...staged].filter(([id]) => id !== currentUserId);
    for (const [id, role] of own === undefined ? changes : [...changes, [currentUserId, own]]) {
      const self = id === currentUserId;
      this.setLeaving(self);
      try {
        page.replaceUser(await this.send(id, self ? { role, current_password: password } : { role }));
        this.unstage(id);
        this.news.delete(id);
        page.errors.delete(id);
        saved += 1;
        if (self) {
          // No admin anymore: this page would answer "No access"
          staged.clear();
          page.deps.location.assign(page.root.dataset.homeUrl);
          return saved;
        }
      } catch (error) {
        this.setLeaving(false);
        const theirs = staleUser(error, id);
        if (theirs) {
          this.mergeStale(theirs, role);
          continue;
        }
        if (self && error instanceof ApiError && error.status === 422 && error.details?.current_password) {
          this.passwordErrors = error.details.current_password; // Shown in the dialog
          continue;
        }
        const message = page.requests.failed(error);
        if (message === null) {
          break;
        }
        page.errors.set(id, message);
      }
    }
    page.render();
    if (saved) {
      page.setStatus(`${plural(saved, "role")} saved`);
    }
    page.requests.flush();
    return saved;
  }
}
