/**
 * The users and roles page (templates/web/admin_users.html), admins only.
 *
 * Role changes are staged: a changed role select is marked and counted, "Save changes" sends one `PATCH` per changed
 * user. Creating a user, changing the username, name and email of a user, setting a password, (de)activating and
 * deleting act immediately. A new user gets a welcome email if the admin asks for it and the server can send emails
 * (`data-mail-configured`): it is asked for once the user is created (`POST users/<uuid>/welcome/`), so that the panel
 * shows the user as created at once, then whether the email was sent. Refusals of the server
 * (e.g. demoting the last admin, 409) are shown on the row of the user.
 *
 * The own role can be changed while another active admin is left. Demoting the own account cannot be undone from this
 * page, so "Save changes" first asks for the password in a dialog (lib/password_dialog.js) and saves the own role last,
 * with the password; a wrong one is shown in the dialog. Once saved, the user is no admin anymore: the page goes to the
 * start page (`data-home-url`) instead of being reloaded into the "No access" page by the header (pages/header.js), see
 * `data-leaving` on the body.
 *
 * The page follows the stream "users" of the WebSocket: the users saved elsewhere, e.g. by another admin or by a user
 * on the profile page, and the times of their last sign-in. The rows are updated in place; a staged role that equals
 * the new one is dropped. The username, name and email form of a user that is open while the user changes is merged
 * three-way like the settings page (pages/admin_settings.js): fields the admin did not touch take the new value, fields
 * only the admin changed are kept, and fields both changed are conflicts that block saving until the admin picks "Use
 * theirs" or "Keep mine". The changes of this page's own requests arrive as well; they are applied once the request
 * is done.
 *
 * A role someone else changed while the page is open is shown at once. An untouched role select takes it and is
 * tagged "updated by bob" until the admin picks a role for that user. A staged role that differs from the new one is a
 * conflict: the box below the row shows both ("Yours: Admin · bob's: Editor") with "Keep mine" and "Use bob's", the
 * banner tells that the user was changed, and "Save changes" waits until the admin picks one (or a role again, or
 * discards it). "Keep mine" saves the staged role based on the new version. Who changed the role and when are those of
 * the user (`role_changed_by` and `role_changed_at`, see service.users.user_dict), also if several changes arrive
 * together; "someone else" and the time the page noticed it if the user does not tell.
 *
 * A staged role is saved based on the `revision` of the user it was staged on or last resolved on (`If-Match`). If the
 * user was changed since without the stream telling (e.g. while it was disconnected), the server refuses it with 412
 * and the current user. If the role was not changed, the role is saved again based on the new version; if it was
 * changed to the staged one, nothing is left to save; otherwise the staged role is a conflict like above.
 *
 * The other changes are based on a version of the user as well. The edit form saves based on the version it was opened
 * on or last merged; a 412 merges the current user into the form like a change of the stream, and the admin checks the
 * merged form and saves it again (based on the new version), after resolving its conflicts, if any. Activating, deactivating and deleting are based
 * on the version of the row that was clicked: a 412 shows the current user on the row with the refusal, unless the user
 * was already (de)activated like the admin wanted. A new password is no conflict and is set regardless. Without a
 * known revision, the changes are made regardless.
 */

import { ApiError, getJSON, handleAuthError, sendJSON } from "../lib/api.js";
import { confirmDialog } from "../lib/confirm_dialog.js";
import { clear, errorAlert, h } from "../lib/dom.js";
import { capitalize, plural } from "../lib/format.js";
import { followConnection, lastChange, newerChange, readLast, showLive } from "../lib/live_line.js";
import { guardUnload } from "../lib/page.js";
import { passwordDialog } from "../lib/password_dialog.js";
import { naturalCompare } from "../lib/sort.js";
import { sharedSocket } from "../lib/socket.js";
import { sameValue, threeWay } from "../config/merge.js";
import { conflictBox, markUpdated, mergeBanner, statusSetter } from "../config/merge_ui.js";
import { clockTime } from "../config/stream.js";
import { adminTabs } from "../admin/common.js";
import {
  canChangeOwnRole,
  changedDetails,
  createPanel,
  detailRow,
  editForm,
  editValues,
  passwordForm,
  roleCards,
  roleConflictBox,
  singleAdminNotice,
  SOMEONE_ELSE,
  userRow,
} from "../admin/users.js";

/** The tooltip of the "Live" line while it is green. */
export const LIVE_HINT =
  "Changes saved elsewhere, e.g. by another admin or on the profile page, are shown here at once.";
/** Who changed a user, for the banner and the conflicts, if not known. */
export const SOMEONE = SOMEONE_ELSE;
/** The labels of the fields of the edit form. */
const EDIT_LABELS = { username: "the username", name: "the full name", email: "the email" };

/** The `If-Match` header of a change based on `revision`; none without a revision. */
const ifMatch = (revision) => (revision ? { "If-Match": `"${revision}"` } : {});
/** The edit form after a 412 without conflicts: the other changes were taken, the admin saves again. */
export const MERGED_TEXT =
  "Changed by someone else meanwhile. Their changes were taken; check the form and save again.";

/** The current user of a refusal of a change of the user `id` that was changed by someone else (412), or null. */
const staleUser = (error, id) =>
  error instanceof ApiError && error.status === 412 && error.details?.id === id ? error.details : null;

/** The content of the dialog before deleting a user (lib/confirm_dialog.js), like before deleting a configuration. */
export function deleteUserDialog(user) {
  return { title: `Delete the user ${user.username}?`, text: "This cannot be undone." };
}

/** Load and render the page. Returns the page state (for tests) or null if loading failed. */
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
  const { usersUrl, homeUrl } = root.dataset;
  const currentUserId = root.dataset.currentUserId; // the UUID of the signed-in admin, like the ids of the users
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

  // staged: id -> role, errors: id -> message, passwordFor/editFor: id of the user whose password/edit form is open;
  // edit/password: the open forms, kept while the rows are rendered again; busy: requests in flight; pending: the
  // users that arrived meanwhile
  const state = {
    users,
    staged: new Map(),
    errors: new Map(),
    passwordFor: null,
    editFor: null,
    edit: null,
    password: null,
    busy: 0,
    pending: null,
    live: { live: true },
    last: null,
    // The errors of the password of the last save of the own role, shown in the dialog
    passwordErrors: null,
    // id -> {role, revision} of the user a staged role was staged on; the ids of the staged roles in conflict
    bases: new Map(),
    roleConflicts: new Set(),
    // id -> {by, at}: who gave a user another role while this page was open and when, see roleNews()
    news: new Map(),
  };
  const liveEl = root.ownerDocument.getElementById("live-line");
  // The last change the server rendered the line with
  state.last = readLast(liveEl);
  /** Show the connection and the last change on the "Live" line. */
  const showLine = () => liveEl && showLive(liveEl, state.live, state.last, LIVE_HINT);
  const tabs = adminTabs({
    active: "users",
    settingsUrl: root.dataset.settingsPageUrl,
    usersUrl: root.dataset.usersPageUrl,
    userCount: users.length,
  });
  const unsaved = h("span", { class: "admin-unsaved", role: "status" });
  const status = h("span", { class: "admin-status", role: "status" });
  // A confirmation such as "alice saved" fades away, see statusSetter
  const setStatus = statusSetter(status, "admin-status");
  const saveButton = h("button", { type: "button", class: "button button--primary admin-save" }, "Save changes");
  tabs.actions.append(status, unsaved, saveButton);
  const tbody = h("tbody", {});
  const noticeSlot = h("div", { class: "admin-notice-slot" });
  const mergeNote = mergeBanner("admin", {
    onReview: () => {
      const name = state.edit?.conflicts.keys().next().value;
      // The first button of the box of a role, in the order of the rows
      (name ? state.edit.form.inputs[name] : tbody.querySelector(".admin-role-conflict button")).focus();
    },
    onDiscard: () => discard(),
  });
  const banner = mergeNote.el;

  const failed = (error) => {
    if (!handleAuthError(error, location)) {
      return error.message;
    }
    return null;
  };
  const sortUsers = () => state.users.sort((a, b) => naturalCompare(a.username, b.username));
  const replaceUser = (user) => {
    state.users = state.users.map((item) => (item.id === user.id ? user : item));
  };
  const updateCounts = () => {
    unsaved.textContent = state.staged.size ? plural(state.staged.size, "unsaved change") : "";
    // A role both changed blocks saving until the admin keeps theirs or mine
    saveButton.disabled = state.staged.size === 0 || state.roleConflicts.size > 0;
    tabs.setCount(state.users.length);
    noticeSlot.replaceChildren(...[singleAdminNotice(state.users, currentUserId)].filter(Boolean));
  };

  /** The open edit form, kept with the values it started from (base) and its conflicts. */
  const editOf = (user) => {
    if (state.edit?.id !== user.id) {
      const form = editForm(user, { onSubmit: (data) => saveDetails(user, data), onCancel: () => openEdit(null) });
      const box = h("div", { class: "admin-edit__theirs" });
      // revision: the version of the user the edits are based on
      state.edit = { id: user.id, form, box, base: editValues(user), revision: user.revision, conflicts: new Map() };
      form.el.addEventListener("input", refreshEdit);
    }
    return state.edit;
  };
  const passwordOf = (user) => {
    if (state.password?.id !== user.id) {
      const form = passwordForm(user, {
        onSubmit: (password) => setPassword(user, password),
        onCancel: () => openPassword(null),
      });
      state.password = { id: user.id, form };
    }
    return state.password;
  };
  /** The conflicts of the edit form and of the staged roles. */
  const conflictCount = () => (state.edit?.conflicts.size ?? 0) + state.roleConflicts.size;
  /** Save of the edit form is disabled while conflicts are unresolved. */
  function refreshEdit() {
    const edit = state.edit;
    if (edit) {
      edit.form.button.disabled = edit.conflicts.size > 0;
    }
    mergeNote.setConflicts(conflictCount());
  }
  /** Forget the staged role of a user; the banner goes with the last conflict. */
  const unstage = (id) => {
    state.staged.delete(id);
    state.bases.delete(id);
    resolveRole(id);
  };
  /** The staged role of a user is no conflict anymore. */
  function resolveRole(id) {
    if (state.roleConflicts.delete(id)) {
      banner.hidden ||= conflictCount() === 0;
    }
  }

  const render = () => {
    if (state.edit && state.edit.id !== state.editFor) {
      state.edit = null;
      banner.hidden ||= state.roleConflicts.size === 0;
    }
    if (state.password && state.password.id !== state.passwordFor) {
      state.password = null;
    }
    // The rows are built again: keep the focus, e.g. while typing in a form when a change arrives
    const active = doc?.activeElement;
    const selection = active?.tagName === "INPUT" ? [active.selectionStart, active.selectionEnd] : null;
    const rows = [];
    for (const user of state.users) {
      const staged = state.staged.get(user.id);
      const news = state.news.get(user.id);
      rows.push(
        userRow(user, {
          staged,
          updatedBy: news && staged === undefined ? news.by : null,
          isSelf: user.id === currentUserId,
          roleLocked: user.id === currentUserId && !canChangeOwnRole(state.users, currentUserId),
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
      if (news && staged !== undefined && state.roleConflicts.has(user.id)) {
        const box = roleConflictBox(
          { mine: staged, theirs: user.role, by: news.by, at: news.at },
          { onKeepMine: () => keepRole(user.id), onUseTheirs: () => useTheirRole(user.id) },
        );
        rows.push(detailRow(user, box));
      }
      if (state.editFor === user.id) {
        const edit = editOf(user);
        rows.push(detailRow(user, edit.form.el, edit.box));
      }
      if (state.passwordFor === user.id) {
        rows.push(detailRow(user, passwordOf(user).form.el));
      }
    }
    tbody.replaceChildren(...rows);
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
    updateCounts();
    refreshEdit();
  };
  /** Send a request of this page. The changes that arrive meanwhile are applied with `flush()` once it is done. */
  const send = async (url, method, body = undefined, headers = {}) => {
    state.busy += 1;
    try {
      return await sendJSON(url, method, body, { fetchFn, doc, headers });
    } finally {
      state.busy -= 1;
    }
  };
  /** Apply the users that arrived while requests were in flight. */
  const flush = () => {
    const pending = state.pending;
    if (!state.busy && pending) {
      state.pending = null;
      merge(pending);
    }
  };
  const startAction = (user) => {
    setStatus("");
    state.errors.delete(user.id);
  };

  function stage(user, role) {
    state.news.delete(user.id); // The admin decided again
    if (role === user.role) {
      unstage(user.id);
    } else {
      state.staged.set(user.id, role);
      state.bases.set(user.id, { role: user.role, revision: user.revision });
      resolveRole(user.id);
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

  /**
   * Change the username, the name and the email address of a user. Returns null on success or the errors for the form.
   */
  async function saveDetails(user, data) {
    const conflicts = state.edit?.conflicts.size ?? 0;
    if (conflicts) {
      return `Resolve ${plural(conflicts, "conflict")} to save`;
    }
    startAction(user);
    let saved;
    const edit = state.edit;
    try {
      // The user as it is now: it may have changed since the form was opened
      const current = state.users.find((item) => item.id === user.id);
      saved = await send(userUrl(user.id), "PATCH", changedDetails(current, data), ifMatch(edit?.revision));
      replaceUser(saved);
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs && edit && edit === state.edit) {
        // Changed by someone else: merge their version like the stream; the admin checks the form and saves again
        replaceUser(theirs);
        mergeEdit(theirs);
        render();
        flush();
        return edit.conflicts.size ? `Resolve ${plural(edit.conflicts.size, "conflict")} to save` : MERGED_TEXT;
      }
      flush();
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      return failed(error) ?? {};
    }
    state.editFor = null;
    if (saved.username !== user.username) {
      // The list is ordered by username, like the server sends it
      sortUsers();
    }
    render();
    setStatus(
      saved.username === user.username ? `${user.username} saved` : `${user.username} renamed to ${saved.username}`,
    );
    flush();
    return null;
  }

  /** Set the password of a user. Returns the error messages for the form (empty on success). */
  async function setPassword(user, password) {
    startAction(user);
    try {
      await send(userUrl(user.id), "PATCH", { password });
    } catch (error) {
      if (error instanceof ApiError && error.status === 422 && error.details?.password) {
        return error.details.password;
      }
      flush();
      const message = failed(error);
      return message === null ? [] : [message];
    }
    state.passwordFor = null;
    render();
    setStatus(`Password of ${user.username} changed`);
    flush();
    return [];
  }

  async function setActive(user, active) {
    startAction(user);
    const done = `${user.username} ${active ? "reactivated" : "deactivated"}`;
    try {
      replaceUser(await send(userUrl(user.id), "PATCH", { is_active: active }, ifMatch(user.revision)));
      setStatus(done);
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs) {
        replaceUser(theirs);
      }
      if (theirs?.is_active === active) {
        setStatus(done); // Someone else (de)activated the user already: nothing left to do
      } else {
        const message = failed(error);
        if (message !== null) {
          state.errors.set(user.id, message);
        }
      }
    }
    render();
    flush();
  }

  async function remove(user) {
    if ((await confirmDelete(deleteUserDialog(user))) === null) {
      return false;
    }
    startAction(user);
    let removed = false;
    try {
      await send(userUrl(user.id), "DELETE", undefined, ifMatch(user.revision));
      state.users = state.users.filter((item) => item.id !== user.id);
      unstage(user.id);
      setStatus(`${user.username} deleted`);
      removed = true;
    } catch (error) {
      const theirs = staleUser(error, user.id);
      if (theirs) {
        replaceUser(theirs); // Changed meanwhile: the admin decides again on the current user
      }
      const message = failed(error);
      if (message !== null) {
        state.errors.set(user.id, message);
      }
    }
    render();
    flush();
    return removed;
  }

  /** Mark the page as leaving by itself, so that the header does not reload it, see the module docstring. */
  const setLeaving = (on) => {
    if (on) {
      root.ownerDocument.body.dataset.leaving = "true";
    } else {
      delete root.ownerDocument.body.dataset.leaving;
    }
  };

  /**
   * Send a staged role based on the version of the user it was staged on, see the module docstring. A 412 of a user
   * whose role was not changed sends it again based on the new version; other errors are thrown.
   */
  async function sendRole(id, body) {
    for (;;) {
      const base = state.bases.get(id);
      try {
        return await send(userUrl(id), "PATCH", body, ifMatch(base.revision));
      } catch (error) {
        const current = error instanceof ApiError && error.status === 412 ? error.details : null;
        if (current?.role !== base.role) {
          throw error;
        }
        replaceUser(current);
        state.bases.set(id, { role: current.role, revision: current.revision });
      }
    }
  }

  /**
   * Who gave `user` another role than the one of `shown` (the version on the page) and when: those of the user if it
   * tells a newer change than `shown`, else "someone else" now. Remembered for the tag and the conflict.
   */
  function roleNews(shown, user) {
    const known = user.role_changed_by && user.role_changed_at !== shown.role_changed_at;
    const news = {
      by: known ? user.role_changed_by : SOMEONE,
      at: clockTime(known ? user.role_changed_at : now().toISOString()),
    };
    state.news.set(user.id, news);
    return news;
  }

  /**
   * The user of a staged role was changed by someone else, also the role (412 with the current user): the stream
   * missed it, e.g. while it was disconnected.
   */
  function staleRole(user, role) {
    const shown = state.users.find((item) => item.id === user.id);
    replaceUser(user);
    if (user.role === role) {
      unstage(user.id); // Nothing left to save
      return;
    }
    roleConflict(user, roleNews(shown, user));
  }

  /** The role of `user` was changed by someone else (`news`) and differs from the staged one: a conflict. */
  function roleConflict(user, news) {
    state.bases.set(user.id, { role: user.role, revision: user.revision });
    state.roleConflicts.add(user.id);
    const title = `${user.username} was changed at ${news.at} while you were editing.`;
    mergeNote.show(title, news.by, { conflicts: conflictCount() });
  }

  /** "Keep mine" of a role conflict: the staged role stays and is saved based on their version. */
  function keepRole(id) {
    resolveRole(id);
    render();
  }

  /** "Use theirs" of a role conflict: the staged role is dropped. */
  function useTheirRole(id) {
    unstage(id);
    render();
  }

  /**
   * Save the staged roles, one `PATCH` per user. The own role needs the current `password`: without it, the dialog
   * asks for it and nothing is saved yet. Returns the number of roles saved.
   */
  async function save(password = null) {
    if (state.roleConflicts.size) {
      return 0;
    }
    const own = state.staged.get(currentUserId);
    if (own !== undefined && password === null) {
      ownDialog.open();
      return 0;
    }
    setStatus("");
    saveButton.disabled = true;
    state.passwordErrors = null;
    let saved = 0;
    // The own role last: the admin is no longer one afterwards
    const changes = [...state.staged].filter(([id]) => id !== currentUserId);
    for (const [id, role] of own === undefined ? changes : [...changes, [currentUserId, own]]) {
      const self = id === currentUserId;
      setLeaving(self);
      try {
        replaceUser(await sendRole(id, self ? { role, current_password: password } : { role }));
        unstage(id);
        state.news.delete(id);
        state.errors.delete(id);
        saved += 1;
        if (self) {
          // No admin anymore: this page would answer "No access"
          state.staged.clear();
          location.assign(homeUrl);
          return saved;
        }
      } catch (error) {
        setLeaving(false);
        if (error instanceof ApiError && error.status === 412 && error.details?.id === id) {
          staleRole(error.details, role);
          continue;
        }
        if (self && error instanceof ApiError && error.status === 422 && error.details?.current_password) {
          state.passwordErrors = error.details.current_password; // Shown in the dialog
          continue;
        }
        const message = failed(error);
        if (message === null) {
          break;
        }
        state.errors.set(id, message);
      }
    }
    render();
    if (saved) {
      setStatus(`${plural(saved, "role")} saved`);
    }
    flush();
    return saved;
  }

  /**
   * The dialog that asks for the password before the own role is saved. Confirm saves the staged roles with it; an
   * error of the password is shown in the dialog, which stays open; other errors close it and are shown on the rows.
   * Cancel and Esc close it without saving; the staged roles stay.
   */
  const ownDialog = passwordDialog({
    doc: root.ownerDocument,
    onConfirm: async (password) => {
      const saved = await save(password);
      return state.passwordErrors ? { passwordErrors: state.passwordErrors } : saved;
    },
  });

  async function create(data) {
    setStatus("");
    // The welcome email is no part of the user: it is sent once the user exists, see sendWelcome
    const { send_welcome: welcome = false, include_password: includePassword = false, ...fields } = data;
    let user;
    try {
      user = await send(usersUrl, "POST", fields);
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) {
        return error.details ?? error.message;
      }
      flush();
      if (error instanceof ApiError && error.status === 409) {
        return { username: [error.message] };
      }
      return failed(error) ?? {};
    }
    state.users = [...state.users.filter((item) => item.id !== user.id), user];
    sortUsers();
    render();
    if (welcome) {
      state.welcome = sendWelcome(user, includePassword ? fields.password : null);
    }
    flush();
    return null;
  }

  /**
   * Send the welcome email of the new `user`, with `password` if not null: the panel shows that it is being sent,
   * then the result. The server sends it to the end even if the admin leaves the page meanwhile.
   */
  async function sendWelcome(user, password) {
    const done = panel.welcomePending(`Sending the welcome email to ${user.email}…`);
    const body = password === null ? { include_password: false } : { include_password: true, password };
    let result;
    try {
      // Not counted as busy: the users that arrive meanwhile need not wait for the email
      result = await sendJSON(`${userUrl(user.id)}welcome/`, "POST", body, { fetchFn, doc });
    } catch (error) {
      const message = failed(error);
      result = message === null ? null : { sent: false, message: `The welcome email was not sent: ${message}` };
    }
    if (result !== null) {
      done(result);
    }
  }

  const resolve = (name) => {
    const edit = state.edit;
    edit.conflicts.get(name)?.remove();
    edit.conflicts.delete(name);
    edit.form.fields[name].el.classList.remove("admin-conflict");
    // The banner was about the conflicts: it goes with the last one
    banner.hidden ||= edit.conflicts.size === 0;
    refreshEdit();
  };
  /** Show the new value of a field of the edit form both changed, below the form. */
  const showConflict = (name, value) => {
    const edit = state.edit;
    const field = edit.form.fields[name];
    const box = conflictBox("admin", {
      title: `${capitalize(SOMEONE)} set ${EDIT_LABELS[name]}`,
      value,
      empty: "empty",
      onUseTheirs: () => ((field.control.value = value), resolve(name)),
      onKeepMine: () => resolve(name),
    });
    field.el.classList.add("admin-conflict");
    // A conflict that changed again keeps its place
    const previous = edit.conflicts.get(name);
    if (previous) {
      previous.replaceWith(box);
    } else {
      edit.box.append(box);
    }
    edit.conflicts.set(name, box);
  };
  /** Merge the new version of the user of the open edit form into it, see the module docstring. */
  const mergeEdit = (user) => {
    const edit = state.edit;
    const theirs = editValues(user);
    // The edits are based on this version now, also if only other fields (e.g. the role) were changed
    edit.revision = user.revision;
    if (sameValue(edit.base, theirs)) {
      return;
    }
    const { inputs, fields } = edit.form;
    const mine = Object.fromEntries(Object.entries(inputs).map(([name, input]) => [name, input.value]));
    const result = threeWay(edit.base, theirs, mine);
    edit.base = theirs;
    for (const name of result.take) {
      inputs[name].value = theirs[name];
      // The tag goes after the text of the label; who changed it is not known
      markUpdated("admin", fields[name].el, fields[name].el.firstChild);
    }
    for (const name of result.same) {
      resolve(name);
    }
    for (const name of result.conflicts) {
      showConflict(name, theirs[name]);
    }
    if (result.dirty) {
      mergeNote.show(
        `${user.username} was changed at ${clockTime(now().toISOString())} while you were editing.`,
        SOMEONE,
        { conflicts: edit.conflicts.size, taken: result.take.length },
      );
    }
    refreshEdit();
  };
  /** Show the new username, name and email in the edit form instead of the edits, and the roles of the conflicts. */
  const discard = () => {
    const edit = state.edit;
    if (edit) {
      for (const name of [...edit.conflicts.keys()]) {
        resolve(name);
      }
      for (const [name, input] of Object.entries(edit.form.inputs)) {
        input.value = edit.base[name];
      }
    }
    const roles = [...state.roleConflicts];
    for (const id of roles) {
      unstage(id);
    }
    banner.hidden = true;
    if (roles.length) {
      render();
    }
  };

  /**
   * Remember the roles that someone else changed: the users of `next` whose role differs from the one shown, see
   * roleNews(). The changes of this page's own requests are applied before (see `flush()`), so they are not noted.
   */
  function noteRoleChanges(next) {
    const noted = [];
    for (const user of next) {
      const shown = state.users.find((item) => item.id === user.id);
      if (shown && shown.role !== user.role) {
        noted.push([user, roleNews(shown, user)]);
      }
    }
    return noted;
  }

  /** Show the users saved elsewhere, see the module docstring. */
  function merge(next) {
    const noted = noteRoleChanges(next);
    const ids = new Set(next.map((user) => user.id));
    for (const user of state.users.filter((item) => !ids.has(item.id))) {
      unstage(user.id);
      state.errors.delete(user.id);
      if (state.editFor === user.id || state.passwordFor === user.id) {
        setStatus(`${user.username} was deleted meanwhile`);
        state.editFor = state.editFor === user.id ? null : state.editFor;
        state.passwordFor = state.passwordFor === user.id ? null : state.passwordFor;
      }
    }
    state.users = next;
    for (const [id, role] of [...state.staged]) {
      if (next.find((user) => user.id === id).role === role) {
        unstage(id);
      }
    }
    for (const [user, news] of noted) {
      if (state.staged.has(user.id)) {
        roleConflict(user, news);
      }
    }
    if (!canChangeOwnRole(next, currentUserId)) {
      unstage(currentUserId); // The other admins were demoted meanwhile: the own role is locked again
    }
    const edited = next.find((user) => user.id === state.edit?.id);
    if (edited) {
      mergeEdit(edited);
    }
    render();
  }

  saveButton.addEventListener("click", () => save());
  const panel = createPanel({ onCreate: create, mailConfigured: root.dataset.mailConfigured === "true", doc });
  render();
  clear(root).append(
    tabs.el,
    h(
      "div",
      { class: "split" },
      h(
        "section",
        { class: "split__main", aria: { label: "Users" } },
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
            tbody,
          ),
        ),
        noticeSlot,
      ),
      panel.el,
    ),
  );
  const hasChanges = () => state.staged.size > 0;
  if (socket) {
    follow(socket);
  }
  Object.assign(state, {
    merge,
    discard,
    banner,
    save,
    ownDialog,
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

  /** Follow the users (the stream "users") and the connection of the WebSocket. */
  function follow(liveSocket) {
    followConnection(liveSocket, win, (status) => {
      state.live = status;
      showLine();
    });
    liveSocket.subscribe("users", (next) => {
      state.last = newerChange(state.last, lastChange(next));
      showLine();
      state.pending = next.users;
      flush();
    });
  }
}

export function autoMount(doc = globalThis.document) {
  const root = doc?.getElementById("admin-users");
  return root ? mount(root) : null;
}

autoMount();
