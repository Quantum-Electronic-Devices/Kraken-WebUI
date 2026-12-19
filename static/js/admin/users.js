/**
 * Building blocks of the users page (pages/admin_users.js): role cards, table rows, the inline forms and the "New user"
 * panel.
 */

import { alertBox, h, stateBadge } from "../lib/dom.js";
import { formatDateTime } from "../lib/format.js";

export const ROLES = [
  {
    value: "viewer",
    label: "Viewer",
    description: "Sees topology, live data and configuration. Cannot change anything.",
  },
  { value: "editor", label: "Editor", description: "Also creates, edits and deletes hosts and sensors." },
  { value: "admin", label: "Admin", description: "Also manages service settings and users." },
];

export const PASSWORD_HINT = "at least 8 characters, not a common password";
/** The tag of a user who must still change the password an admin set, and its tooltip. */
export const PASSWORD_PENDING = "must change password";
export const PASSWORD_PENDING_HINT = "An admin set the password: the user must change it after signing in";

/** "Viewer" for "viewer" */
export function roleLabel(role) {
  return ROLES.find((item) => item.value === role)?.label ?? role;
}

/** The tag of a role: viewer grey, editor amber, admin red. */
export function roleTag(role) {
  return h("span", { class: ["tag", `role-tag--${role}`] }, role);
}

/** The three cards explaining the roles. */
export function roleCards() {
  return h(
    "div",
    { class: "admin-roles" },
    ROLES.map((role) =>
      h("div", { class: "admin-role" }, roleTag(role.value), h("div", { class: "admin-role__text" }, role.description)),
    ),
  );
}

/** "Patrick Baus" */
export function fullName(user) {
  return [user.first_name, user.last_name].filter(Boolean).join(" ");
}

/** Split a full name into the first and last name of the Django user: "Ada King Lovelace" -> ["Ada", "King Lovelace"]. */
export function splitName(text) {
  const [first = "", ...rest] = text.trim().split(/\s+/);
  return { first_name: first, last_name: rest.join(" ") };
}

/**
 * The fields of the edit form (`data`: {username, first_name, last_name, email}) that differ from `user`, for the
 * `PATCH`. A full
 * name can be split in several ways ("Mary Ann" + "Smith" or "Mary" + "Ann Smith"), so the first and last name are
 * only sent if the full name changed. Fields that are not given are not changed.
 */
export function changedDetails(user, data) {
  const changes = {};
  if (("first_name" in data || "last_name" in data) && fullName(data) !== fullName(user)) {
    changes.first_name = data.first_name ?? "";
    changes.last_name = data.last_name ?? "";
  }
  if ("email" in data && data.email !== user.email) {
    changes.email = data.email;
  }
  if ("username" in data && data.username !== user.username) {
    changes.username = data.username;
  }
  return changes;
}

/** The active admins of a user list. */
export function activeAdmins(users) {
  return users.filter((user) => user.role === "admin" && user.is_active);
}

/** The tooltip of the own role select while no other active admin is left. */
export const OWN_ROLE_LOCKED = "Make another user admin before you can change your own role";

/** Whether the admin `currentUserId` may change their own role: another active admin is left. */
export function canChangeOwnRole(users, currentUserId) {
  return activeAdmins(users).some((user) => user.id !== currentUserId);
}

/** The amber notice shown when only one active admin is left. */
export function singleAdminNotice(users, currentUserId) {
  const admins = activeAdmins(users);
  if (admins.length !== 1) {
    return null;
  }
  const [admin] = admins;
  const text =
    admin.id === currentUserId
      ? `${admin.username} is the only admin. Make another user admin before you can change your own role.`
      : `${admin.username} is the only admin. It cannot be demoted, deactivated or deleted.`;
  return alertBox("warning", "warning", text, { class: "admin-notice" });
}

/** A labelled field of a form with an optional hint and the error messages of the field below the control. */
export function formField(name, label, control, hint = null) {
  const error = h("span", { class: "field__error", hidden: true, dataset: { errorOf: name } });
  const el = h(
    "label",
    { class: "field" },
    label,
    hint ? h("span", { class: "field__hint" }, hint) : null,
    control,
    error,
  );
  return { el, control, error };
}

/**
 * Show the errors of the API on the fields of a form. `targets` maps the field names of the API to fields of
 * `formField` (or `{error}` without a control); an error message string and the errors of other fields go to `alert`.
 * `errors` is {field: [messages]} or a message string, {} clears all errors.
 */
export function showFieldErrors(targets, alert, errors) {
  for (const target of new Set(Object.values(targets))) {
    target.error.hidden = true;
    target.error.textContent = "";
    target.control?.removeAttribute("aria-invalid");
  }
  alert.hidden = true;
  alert.textContent = "";
  if (typeof errors === "string") {
    alert.hidden = false;
    alert.textContent = errors;
    return;
  }
  for (const [key, messages] of Object.entries(errors)) {
    const target = targets[key];
    const el = target?.error ?? alert;
    el.hidden = false;
    el.textContent = [el.textContent, ...messages].filter(Boolean).join(" ");
    target?.control?.setAttribute("aria-invalid", "true");
  }
}

function actionButton(label, onClick, extra = null) {
  return h("button", { type: "button", class: ["link-button", "admin-action", extra], on: { click: onClick } }, label);
}

/**
 * The table row of a user.
 *
 * `staged` is the staged role or undefined, `isSelf` marks the logged-in admin, `roleLocked` disables the role select
 * (the own role while no other active admin is left). The callbacks: `onRole(role)`, `onEdit()` (name and email),
 * `onPassword()`, `onActive(active)` and `onDelete()`.
 */
export function userRow(user, { staged, isSelf, roleLocked = false, onRole, onEdit, onPassword, onActive, onDelete }) {
  const role = staged ?? user.role;
  const select = h(
    "select",
    {
      id: `role-${user.id}`,
      class: ["admin-select", staged !== undefined ? "admin-select--changed" : null],
      disabled: roleLocked,
      title: roleLocked
        ? OWN_ROLE_LOCKED
        : staged !== undefined
          ? `Changed from ${roleLabel(user.role)}, not saved yet`
          : null,
      on: { change: (event) => onRole(event.target.value) },
    },
    ROLES.map((item) => h("option", { value: item.value, selected: item.value === role }, item.label)),
  );
  const name = fullName(user);
  const edit = [actionButton("Edit", onEdit, "admin-action--edit"), " · "];
  const actions = isSelf
    ? [edit, actionButton("Change password", onPassword, "admin-action--password")]
    : [
        edit,
        // A deactivated user cannot sign in, so its password is only reset after reactivating it.
        user.is_active ? [actionButton("Reset password", onPassword, "admin-action--password"), " · "] : null,
        actionButton(
          user.is_active ? "Deactivate" : "Reactivate",
          () => onActive(!user.is_active),
          "admin-action--active",
        ),
        " · ",
        actionButton("Delete", onDelete, "admin-action--delete"),
      ];
  return h(
    "tr",
    { class: user.is_active ? null : "is-disabled", dataset: { userId: String(user.id) } },
    h(
      "td",
      {},
      h("span", { class: "table__title" }, user.username),
      isSelf ? h("span", { class: "admin-you" }, "you") : null,
      name ? h("div", { class: "table__sub" }, name) : null,
    ),
    h(
      "td",
      { class: "admin-email" },
      user.email || h("span", { class: "muted", title: "No email address" }, "–"),
      user.email && user.email_verified === false
        ? h(
            "span",
            { class: "tag admin-unconfirmed", title: "The user has not opened the link sent to the address yet" },
            "not confirmed",
          )
        : null,
      user.email && user.email_verified === true
        ? h(
            "span",
            { class: "tag admin-confirmed", title: "The user opened the link sent to the address" },
            "confirmed",
          )
        : null,
    ),
    h("td", {}, h("label", { class: "visually-hidden", for: select.id }, `Role of ${user.username}`), select),
    h(
      "td",
      {},
      stateBadge(user.is_active),
      // A password an admin set, see service/password_change.py
      user.must_change_password
        ? h("span", { class: "tag admin-password-pending", title: PASSWORD_PENDING_HINT }, PASSWORD_PENDING)
        : null,
    ),
    h("td", { class: "admin-date" }, user.last_login ? formatDateTime(user.last_login) : "Never"),
    h("td", { class: "table__actions" }, actions),
  );
}

/** A full-width row below a user row, e.g. an error or the password form. */
export function detailRow(user, ...content) {
  return h(
    "tr",
    { class: "admin-detail", dataset: { detailOf: String(user.id) } },
    h("td", { colspan: "6" }, ...content),
  );
}

/**
 * The inline form to set the password of a user. `onSubmit(password)` returns the error messages (empty on success).
 */
export function passwordForm(user, { onSubmit, onCancel }) {
  const id = `password-${user.id}`;
  const input = h("input", { id, class: "input", type: "password", autocomplete: "new-password" });
  const error = h("span", { class: "field__error", hidden: true });
  const submit = async () => {
    const messages = await onSubmit(input.value);
    error.hidden = messages.length === 0;
    error.textContent = messages.join(" ");
    input.setAttribute("aria-invalid", messages.length ? "true" : "false");
  };
  const form = h(
    "form",
    {
      class: "admin-password",
      on: {
        submit: (event) => {
          event.preventDefault();
          submit();
        },
      },
    },
    h(
      "label",
      { class: "field admin-password__field", for: id },
      `New password for ${user.username}`,
      h("span", { class: "field__hint" }, PASSWORD_HINT),
      input,
      error,
    ),
    h("button", { type: "submit", class: "button button--primary button--small" }, "Set password"),
    h("button", { type: "button", class: "button button--small", on: { click: onCancel } }, "Cancel"),
  );
  return { el: form, input, error, submit };
}

/** The values of the edit form of a user: {username, name, email}. */
export function editValues(user) {
  return { username: user.username, name: fullName(user), email: user.email };
}

/**
 * The inline form to change the username, the full name and the email address of a user. `onSubmit(data)` sends the
 * changes and returns null on success or the error, either {field: [messages]} or a message string. Returns the form
 * with its `inputs` and `fields` ({username, name, email}) and its save `button`.
 */
export function editForm(user, { onSubmit, onCancel }) {
  const username = h("input", {
    class: "input",
    type: "text",
    name: "username",
    value: user.username,
    autocomplete: "off",
    spellcheck: "false",
  });
  const name = h("input", {
    class: "input",
    type: "text",
    name: "full_name",
    value: fullName(user),
    autocomplete: "off",
  });
  const email = h("input", {
    class: "input",
    type: "email",
    name: "email",
    value: user.email,
    autocomplete: "off",
    spellcheck: "false",
  });
  const fields = {
    username: formField("username", "Username", username, "used to sign in"),
    name: formField("name", "Full name", name, "first and last name"),
    email: formField("email", "Email", email, "optional, can be used to sign in"),
  };
  const alert = h("span", { class: "field__error admin-edit__error", role: "alert", hidden: true });
  const button = h("button", { type: "submit", class: "button button--primary button--small" }, "Save");
  const targets = { username: fields.username, first_name: fields.name, last_name: fields.name, email: fields.email };
  const submit = async () => {
    const errors = await onSubmit({
      username: username.value.trim(),
      ...splitName(name.value),
      email: email.value.trim(),
    });
    showFieldErrors(targets, alert, errors ?? {});
    return errors;
  };
  const form = h(
    "form",
    {
      class: "admin-password admin-edit",
      novalidate: true,
      aria: { label: `Username, name and email of ${user.username}` },
      on: {
        submit: (event) => {
          event.preventDefault();
          submit();
        },
      },
    },
    fields.username.el,
    fields.name.el,
    fields.email.el,
    // Invisible copies of a label and a hint keep the buttons level with the inputs, also below an error
    h(
      "div",
      { class: "field admin-edit__actions" },
      h("span", { class: "admin-edit__spacer", aria: { hidden: "true" } }, "\u00a0"),
      h("span", { class: "field__hint admin-edit__spacer", aria: { hidden: "true" } }, "\u00a0"),
      h(
        "div",
        { class: "admin-edit__buttons" },
        button,
        h("button", { type: "button", class: "button button--small", on: { click: onCancel } }, "Cancel"),
      ),
    ),
    alert,
  );
  return { el: form, inputs: { username, name, email }, fields, button, alert, submit };
}

/**
 * The "New user" side panel. `onCreate(data)` sends the user and returns null on success or the error, either
 * {field: [messages]} or a message string.
 */
export function createPanel({ onCreate }) {
  const username = h("input", {
    class: "input",
    type: "text",
    name: "username",
    autocomplete: "off",
    spellcheck: "false",
  });
  const name = h("input", { class: "input", type: "text", name: "full_name", autocomplete: "off" });
  const email = h("input", { class: "input", type: "email", name: "email", autocomplete: "off", spellcheck: "false" });
  const password = h("input", { class: "input", type: "password", name: "password", autocomplete: "new-password" });
  const radios = ROLES.map((role) =>
    h("input", { type: "radio", name: "new-user-role", value: role.value, checked: role.value === "viewer" }),
  );
  const fields = {
    username: formField("username", "Username", username),
    name: formField("name", "Full name", name, "optional"),
    email: formField("email", "Email", email, "optional, can be used to sign in"),
    password: formField("password", "Initial password", password, PASSWORD_HINT),
  };
  const roleError = h("span", { class: "field__error", hidden: true });
  const alert = h("div", { class: "alert alert--error", role: "alert", hidden: true });
  const status = h("p", { class: "admin-created", role: "status" });
  const targets = {
    username: fields.username,
    password: fields.password,
    first_name: fields.name,
    last_name: fields.name,
    email: fields.email,
    role: { error: roleError },
  };
  const submit = async () => {
    status.textContent = "";
    const data = {
      username: username.value.trim(),
      ...splitName(name.value),
      email: email.value.trim(),
      role: radios.find((radio) => radio.checked).value,
      password: password.value,
    };
    const errors = await onCreate(data);
    showFieldErrors(targets, alert, errors ?? {});
    if (errors === null) {
      status.textContent = `Created ${data.username}.`;
      username.value = "";
      name.value = "";
      email.value = "";
      password.value = "";
      radios[0].checked = true;
    }
    return errors;
  };
  const el = h(
    "aside",
    { class: "split__side card card--accent admin-create", aria: { labelledby: "admin-create-title" } },
    h(
      "form",
      {
        class: "admin-create__form",
        on: {
          submit: (event) => {
            event.preventDefault();
            submit();
          },
        },
      },
      h("h2", { id: "admin-create-title" }, "New user"),
      fields.username.el,
      fields.name.el,
      fields.email.el,
      h(
        "fieldset",
        { class: "admin-radios" },
        h("legend", {}, "Role"),
        ROLES.map((role, index) => h("label", { class: "admin-radio" }, radios[index], role.label)),
        roleError,
      ),
      fields.password.el,
      alert,
      h("button", { type: "submit", class: "button button--primary admin-create__submit" }, "Create user"),
      status,
    ),
  );
  return { el, inputs: { username, name, email, password, radios }, submit, alert, status };
}
