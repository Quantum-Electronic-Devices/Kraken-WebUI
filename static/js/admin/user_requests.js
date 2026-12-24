/**
 * The requests of the users page (pages/admin_users.js) that act immediately: creating a user, changing the username,
 * name and email of a user, setting a password, (de)activating and deleting. The roles are staged and saved by
 * admin/role_changes.js.
 *
 * A new user gets a welcome email if the admin asks for it and the server can send emails (`data-mail-configured`): it
 * is asked for once the user is created (`POST users/<uuid>/welcome/`), and the panel then shows whether it was sent.
 *
 * The changes are based on a version of the user (`If-Match`). The edit form saves based on the version it was opened
 * on or last merged; a 412 merges the current user into the form like a change of the stream, and the admin checks the
 * merged form and saves it again, after resolving its conflicts, if any. Activating, deactivating and deleting are
 * based on the version of the row that was clicked: a 412 shows the current user on the row with the refusal, unless
 * the user was already (de)activated like the admin wanted. A new password is no conflict and is set regardless.
 * Without a known revision, the changes are made regardless.
 *
 * The changes of the page's own requests arrive by the stream as well: the users that arrive during a request are
 * applied once it is done.
 */

import { ApiError, handleAuthError, ifMatch, sendJSON } from "../lib/api.js";
import { isStale, resolveText } from "../lib/conflicts.js";
import { changedDetails } from "./users.js";

/** The edit form after a 412 without conflicts: the other changes were taken, the admin saves again. */
export const MERGED_TEXT =
  "Changed by someone else meanwhile. Their changes were taken; check the form and save again.";

/** The current user of a refusal of a change of the user `id` that was changed by someone else (412), or null. */
export const staleUser = (error, id) => (isStale(error) && error.details?.id === id ? error.details : null);

/** The content of the dialog before deleting a user (lib/confirm_dialog.js), like before deleting a configuration. */
function deleteUserDialog(user) {
  return { title: `Delete the user ${user.username}?`, text: "This cannot be undone." };
}

export class UserRequests {
  /** `page` is the UsersPage: its users, errors, forms and status are updated. */
  constructor(page) {
    this.page = page;
    /** The number of requests in flight. */
    this.busy = 0;
    /** The users that arrived meanwhile. */
    this.pending = null;
    /** The last welcome email being sent (a promise), undefined before the first. */
    this.welcome = undefined;
  }

  /** Send a request of the page. The changes that arrive meanwhile are applied with `flush()` once it is done. */
  async send(url, method, body = undefined, headers = {}) {
    const { fetchFn, doc } = this.page.deps;
    this.busy += 1;
    try {
      return await sendJSON(url, method, body, { fetchFn, doc, headers });
    } finally {
      this.busy -= 1;
    }
  }

  /** The users of the stream: applied at once, or after the requests in flight. */
  receive(users) {
    this.pending = users;
    this.flush();
  }

  /** Apply the users that arrived while requests were in flight. */
  flush() {
    const { pending } = this;
    if (!this.busy && pending) {
      this.pending = null;
      this.page.merge(pending);
    }
  }

  /** The message of an error, or null if the session expired: the notice about it is shown then. */
  failed(error) {
    return handleAuthError(error, this.page.deps.location) ? null : error.message;
  }

  startAction(user) {
    this.page.setStatus("");
    this.page.errors.delete(user.id);
  }

  /**
   * Change the username, the name and the email address of a user. Returns null on success or the errors for the form.
   */
  async saveDetails(user, data) {
    const { page } = this;
    const { edit } = page;
    const conflicts = edit?.conflicts.size ?? 0;
    if (conflicts) {
      return resolveText(conflicts);
    }
    this.startAction(user);
    let saved;
    try {
      // The user as it is now: it may have changed since the form was opened
      const changes = changedDetails(page.user(user.id), data);
      saved = await this.send(page.userUrl(user.id), "PATCH", changes, ifMatch(edit?.revision));
      page.replaceUser(saved);
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs && edit && edit === page.edit) {
        // Changed by someone else: merge their version like the stream; the admin checks the form and saves again
        page.replaceUser(theirs);
        edit.merge(theirs);
        page.render();
        this.flush();
        return edit.conflicts.size ? resolveText(edit.conflicts.size) : MERGED_TEXT;
      }
      this.flush();
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      return this.failed(error) ?? {};
    }
    page.editFor = null;
    if (saved.username !== user.username) {
      // The list is ordered by username, like the server sends it
      page.sortUsers();
    }
    page.render();
    page.setStatus(
      saved.username === user.username ? `${user.username} saved` : `${user.username} renamed to ${saved.username}`,
    );
    this.flush();
    return null;
  }

  /** Set the password of a user. Returns the error messages for the form (empty on success). */
  async setPassword(user, password) {
    const { page } = this;
    this.startAction(user);
    try {
      await this.send(page.userUrl(user.id), "PATCH", { password });
    } catch (error) {
      if (error instanceof ApiError && error.status === 422 && error.details?.password) {
        return error.details.password;
      }
      this.flush();
      const message = this.failed(error);
      return message === null ? [] : [message];
    }
    page.passwordFor = null;
    page.render();
    page.setStatus(`Password of ${user.username} changed`);
    this.flush();
    return [];
  }

  async setActive(user, active) {
    const { page } = this;
    this.startAction(user);
    const done = `${user.username} ${active ? "reactivated" : "deactivated"}`;
    try {
      page.replaceUser(await this.send(page.userUrl(user.id), "PATCH", { is_active: active }, ifMatch(user.revision)));
      page.setStatus(done);
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs) {
        page.replaceUser(theirs);
      }
      if (theirs?.is_active === active) {
        page.setStatus(done); // Someone else (de)activated the user already: nothing left to do
      } else {
        this.showError(user, error);
      }
    }
    page.render();
    this.flush();
  }

  /** Delete a user after a question. Returns whether it was deleted. */
  async remove(user) {
    const { page } = this;
    if ((await page.deps.confirmDelete(deleteUserDialog(user))) === null) {
      return false;
    }
    this.startAction(user);
    let removed = false;
    try {
      await this.send(page.userUrl(user.id), "DELETE", undefined, ifMatch(user.revision));
      page.users = page.users.filter((item) => item.id !== user.id);
      page.roles.unstage(user.id);
      page.setStatus(`${user.username} deleted`);
      removed = true;
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs) {
        page.replaceUser(theirs); // Changed meanwhile: the admin decides again on the current user
      }
      this.showError(user, error);
    }
    page.render();
    this.flush();
    return removed;
  }

  /** Show the refusal of a change on the row of the user (once the rows are rendered). */
  showError(user, error) {
    const message = this.failed(error);
    if (message !== null) {
      this.page.errors.set(user.id, message);
    }
  }

  /** Create a user. Returns null on success or the errors for the panel. */
  async create(data) {
    const { page } = this;
    page.setStatus("");
    // The welcome email is no part of the user: it is sent once the user exists, see sendWelcome
    const { send_welcome: welcome = false, include_password: includePassword = false, ...fields } = data;
    let user;
    try {
      user = await this.send(page.usersUrl, "POST", fields);
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      this.flush();
      if (error instanceof ApiError && error.status === 409) {
        return { username: [error.message] };
      }
      return this.failed(error) ?? {};
    }
    page.users = [...page.users.filter((item) => item.id !== user.id), user];
    page.sortUsers();
    page.render();
    if (welcome) {
      this.welcome = this.sendWelcome(user, includePassword ? fields.password : null);
    }
    this.flush();
    return null;
  }

  /**
   * Send the welcome email of the new `user`, with `password` if not null: the panel shows that it is being sent,
   * then the result. The server sends it to the end even if the admin leaves the page meanwhile.
   */
  async sendWelcome(user, password) {
    const { page } = this;
    const { fetchFn, doc } = page.deps;
    const done = page.panel.welcomePending(`Sending the welcome email to ${user.email}…`);
    const body = password === null ? { include_password: false } : { include_password: true, password };
    let result;
    try {
      // Not counted as busy: the users that arrive meanwhile need not wait for the email
      result = await sendJSON(`${page.userUrl(user.id)}welcome/`, "POST", body, { fetchFn, doc });
    } catch (error) {
      const message = this.failed(error);
      result = message === null ? null : { sent: false, message: `The welcome email was not sent: ${message}` };
    }
    if (result !== null) {
      done(result);
    }
  }
}
