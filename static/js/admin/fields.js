/**
 * The fields of the service settings page, generated from `GET /api/service/settings/` (service.effective.describe).
 *
 * Every field returns a controller {name, field, el, changed(), value(), showErrors(messages), setOverride(text),
 * snapshot(), restore(snapshot), reset(), markUpdated(user)}. `snapshot()` is the state of the input (the edits), which
 * `restore()` puts back, e.g. into the control of a newer version of the settings (pages/admin_settings.js); `reset()`
 * shows the stored value again, `markUpdated(user)` tags a field another admin changed. A value set on this page can
 * be reset to the default ("Reset to default"): the field then shows the default and sends null.
 * `value()` is the value sent with `PATCH settings/`: a string or number sets the field, null clears it (the default
 * is used again). `setOverride(text)` locks the field while another field replaces its value (the credentials in the
 * host URI replace the username and password, the parts of a PostgreSQL URL also the database name, the user and the
 * password of the SMTP URL their fields, see `linkHostCredentials`); null unlocks it again. A password also has
 * `overridden()`, whether the host URI replaces it.
 *
 * A password is only sent to the server it was stored for (`sent_to` of the password field, see
 * service.effective.PASSWORD_DESTINATIONS). If a setting of that server changes, the page asks for the password in a
 * dialog before saving or testing, see `passwordsToEnter`.
 */

import { h, icon } from "../lib/dom.js";
import { lockIcon } from "./common.js";

/** Titles of the known groups. Unknown groups are shown with their `group_label` (or name), so nothing is lost. */
export const GROUPS = {
  config_db: { title: "Kraken config", subtitle: "MongoDB of the sensor daemon", testable: true },
  data_db: { title: "Sensor data", subtitle: "PostgreSQL", testable: true },
  mqtt: { title: "MQTT broker", subtitle: "live data source", testable: true },
  web: { title: "Web interface", subtitle: "sessions and logging", testable: false },
  // testEmail: a button sends a test email to the admin's own address
  email: { title: "Email", subtitle: "SMTP server", testable: true, testEmail: true },
};

/** Shown instead of a password, like service.uri_credentials.MASK. */
export const MASK = "********";

/**
 * The fields whose values are replaced by the parts of a host field, with the parser of the host: it returns the text
 * shown in each replaced field, or null for a field that is not replaced.
 */
export const HOST_CREDENTIALS = {
  // MongoDB: credentials in the host replace both the username and the password.
  config_db_host: {
    fields: { username: "config_db_username", password: "config_db_password" },
    parse: (host) => {
      const credentials = hostCredentials(host);
      return {
        username: credentials ? credentials.username : null,
        password: credentials ? (credentials.hasPassword ? MASK : "Not set") : null,
      };
    },
  },
  // SMTP: the user and the password given in the URL replace their fields each, like PostgreSQL (service.smtp_url).
  email_host: {
    fields: { username: "email_username", password: "email_password" },
    parse: (host) => {
      const credentials = smtpCredentials(host);
      return { username: credentials?.username || null, password: credentials?.hasPassword ? MASK : null };
    },
  },
  // PostgreSQL: every part given in the URL replaces its field, the others are used (service.postgres).
  data_db_host: {
    fields: { username: "data_db_username", password: "data_db_password", database: "data_db_name" },
    parse: (host) => {
      const parts = postgresUrlParts(host);
      return {
        username: parts?.username ?? null,
        password: parts?.hasPassword ? MASK : null,
        database: parts?.database ?? null,
      };
    },
  },
};

// What has to be removed from the host to set a field, that the host overrides, on this page. MongoDB credentials
// replace both fields, so both name them; a part of a PostgreSQL URL replaces only its own field.
const OVERRIDE_PARTS = {
  config_db_username: "the credentials",
  config_db_password: "the credentials",
  data_db_username: "the user name",
  data_db_password: "the password",
  data_db_name: "the database name",
  email_username: "the user name",
  email_password: "the password",
};

/** The note shown under a field, while the host overrides it. */
export function overrideNoteText(name) {
  return `Taken from the host URL. Remove ${OVERRIDE_PARTS[name] ?? "it"} from the host URL to set it here.`;
}

const SOURCES = {
  environment: { label: "environment", title: "Set by an environment variable, locked here" },
  host: { label: "host URL", title: "Taken from the host URL, locked here" },
  ui: { label: "set here", title: "Stored by this page" },
  default: { label: "default", title: "Built-in default" },
};

/** The tag showing where the effective value comes from. */
export function sourceTag(source) {
  const info = SOURCES[source] ?? { label: source, title: source };
  return h(
    "span",
    { class: ["source-tag", `source-tag--${SOURCES[source] ? source : "default"}`], title: info.title },
    source === "environment" || source === "host" ? lockIcon() : null,
    info.label,
  );
}

/** The legend of the source tags above the sections. */
export function sourceLegend() {
  const item = (source, text) => h("span", { class: "admin-legend__item" }, sourceTag(source), text);
  return h(
    "div",
    { class: "admin-legend" },
    item("environment", "set by an environment variable, locked here"),
    item("ui", "stored by this page"),
    item("default", "built-in default"),
  );
}

/** Group the fields by `group`, keeping the order of the API. */
export function sectionsOf(fields) {
  const sections = new Map();
  for (const field of fields) {
    if (!sections.has(field.group)) {
      const known = GROUPS[field.group];
      sections.set(field.group, {
        group: field.group,
        title: known?.title ?? field.group_label ?? field.group,
        subtitle: known?.subtitle ?? null,
        testable: known?.testable ?? false,
        testEmail: known?.testEmail ?? false,
        fields: [],
      });
    }
    sections.get(field.group).fields.push(field);
  }
  return [...sections.values()];
}

/** Whether a field holds a number (rendered as a number input and sent as a number). */
export function isNumeric(field) {
  if (field.type) {
    return field.type === "integer" || field.type === "number";
  }
  return typeof field.value === "number" || typeof field.default === "number";
}

/** Convert the text of an input to the value sent to the API. Empty clears the field. */
export function parseValue(field, text) {
  const trimmed = text.trim();
  if (trimmed === "") {
    return null;
  }
  if (isNumeric(field)) {
    const number = Number(trimmed);
    return Number.isFinite(number) ? number : trimmed;
  }
  return trimmed;
}

/** The text of a value in an input: empty for none. */
export function displayText(value) {
  return value === null || value === undefined ? "" : String(value);
}

function lockedNote(field) {
  return h(
    "span",
    { class: "field__hint" },
    "Set by ",
    h("span", { class: "mono" }, field.env_var),
    field.is_secret ? " (or its _FILE secret)" : "",
    ". Remove the variable to manage it here.",
  );
}

/**
 * Decode a user name as the server stores it (service.mongo_uri.encode_credentials): "%" with two hex digits is an
 * escape, everything else is meant literally. Invalid escapes are shown as typed.
 */
function decodeUserinfo(text) {
  try {
    return decodeURIComponent(text.replace(/%(?![0-9A-Fa-f]{2})/g, "%25").replaceAll("+", "%2B"));
  } catch {
    return text;
  }
}

/**
 * The end of the user information ("@") of a URI after its scheme, found like the server does
 * (service.uri_credentials, defensively, so that unencoded special characters, which the server encodes, are
 * allowed): the last "@" before the "?" of the options. -1 without user information.
 */
function userinfoEnd(uri, start) {
  const query = uri.indexOf("?", start);
  let at = uri.lastIndexOf("@", query < 0 ? uri.length : query - 1);
  if (at < start && query >= 0 && !uri.slice(start, query).includes("/")) {
    at = uri.lastIndexOf("@"); // An unescaped "?" in the password
  }
  return at < start ? -1 : at;
}

/** Split user information into the decoded user name and whether a password is given. */
function splitUserinfo(userinfo) {
  const colon = userinfo.indexOf(":");
  return {
    username: decodeUserinfo(colon < 0 ? userinfo : userinfo.slice(0, colon)),
    hasPassword: colon >= 0 && colon < userinfo.length - 1,
  };
}

/**
 * The credentials in a MongoDB connection string, found like the server does: {username, hasPassword}, or null without
 * user information.
 */
export function hostCredentials(host) {
  const uri = String(host ?? "").trim();
  const scheme = /^mongodb(\+srv)?:\/\//.exec(uri);
  if (!scheme) {
    return null;
  }
  const at = userinfoEnd(uri, scheme[0].length);
  return at < 0 ? null : splitUserinfo(uri.slice(scheme[0].length, at));
}

/**
 * The credentials in an SMTP URL (smtp://, smtp+tls://, smtp+ssl://), found like the server does: {username,
 * hasPassword}, or null without user information.
 */
export function smtpCredentials(host) {
  const uri = String(host ?? "").trim();
  const scheme = /^smtp(\+tls|\+ssl)?:\/\//i.exec(uri);
  if (!scheme) {
    return null;
  }
  const at = userinfoEnd(uri, scheme[0].length);
  return at < 0 ? null : splitUserinfo(uri.slice(scheme[0].length, at));
}

/** Decode a database name like django-environ (unquote_plus). Invalid escapes are shown as typed. */
function decodeName(text) {
  try {
    return decodeURIComponent(text.replaceAll("+", " "));
  } catch {
    return text;
  }
}

/**
 * The parts of a PostgreSQL URL that replace the separate settings, read like django-environ does on the server
 * (service.postgres): {username, hasPassword, database}, with null for a part that is not given, or null if the host is
 * no URL (hostname[:port]). The database name is the path; if it starts with "/" (a socket directory as in
 * postgres:////var/run/postgresql/sensors), its last segment.
 */
export function postgresUrlParts(host) {
  const uri = String(host ?? "").trim();
  const scheme = /^(postgres|postgresql|psql|pgsql|postgis):\/\//i.exec(uri);
  if (!scheme) {
    return null;
  }
  const start = scheme[0].length;
  const at = userinfoEnd(uri, start);
  const credentials = at < 0 ? { username: "", hasPassword: false } : splitUserinfo(uri.slice(start, at));
  const rest = uri.slice(at < 0 ? start : at + 1);
  const slash = rest.search(/[/?]/);
  const path = slash < 0 || rest[slash] === "?" ? "" : rest.slice(slash + 1).split("?")[0];
  const name = decodeName(path);
  const database = name.startsWith("/") ? name.slice(name.lastIndexOf("/") + 1) : name;
  return { username: credentials.username || null, hasPassword: credentials.hasPassword, database: database || null };
}

/** The label with the source tag. `setSource(source)` replaces the tag. */
function labelRow(field, id) {
  let tag = sourceTag(field.source);
  const el = h("span", { class: "admin-field__label" }, h("label", { for: id }, field.label), tag);
  const setSource = (source) => {
    const next = sourceTag(source);
    tag.replaceWith(next);
    tag = next;
  };
  return { el, setSource };
}

function overrideNote(name) {
  return h("span", { class: "field__hint admin-override", hidden: true }, overrideNoteText(name));
}

/** Tag the label of a field another admin changed. */
function markUpdated(el, user) {
  el.classList.add("admin-updated");
  el.querySelector(".admin-field__label label").after(
    h("span", { class: "admin-updated-tag" }, user ? `updated by ${user}` : "updated"),
  );
}

function errorsSlot() {
  const el = h("span", { class: "field__error", hidden: true });
  const show = (control, messages) => {
    el.hidden = messages.length === 0;
    el.textContent = messages.join(" ");
    control.setAttribute("aria-invalid", messages.length ? "true" : "false");
  };
  return { el, show };
}

/** The text of an empty input: the example of the field (e.g. the SMTP URL), else its default, else "Not set". */
export function placeholderOf(field) {
  if (field.placeholder) {
    return field.placeholder;
  }
  return field.default === null || field.default === undefined ? "Not set" : String(field.default);
}

/** Whether a field holds hosts or a URL: the MongoDB and PostgreSQL hosts, the MQTT brokers and the SMTP server. */
export function isHostField(name) {
  return name.endsWith("_host") || name.endsWith("_hosts");
}

/**
 * The value after pressing the up (+1) or down (-1) arrow in a decimal field: the next whole number, within the bounds.
 * The browser would step from the minimum instead, e.g. from 2 to 2.1 with the minimum 0.1. An empty or invalid value
 * steps from the default (else from 0).
 */
export function stepWhole(value, direction, min, max, fallback) {
  const typed = value === "" ? NaN : Number(value);
  const number = Number.isFinite(typed) ? typed : Number(fallback ?? 0);
  const next = direction > 0 ? Math.floor(number) + 1 : Math.ceil(number) - 1;
  return Math.min(max ?? Infinity, Math.max(min ?? -Infinity, next));
}

function plainControl(field, id) {
  const initial = displayText(field.value);
  const choices = field.choices ?? [];
  // Names are typed like prose; hosts, numbers and topics are shown in the monospace font.
  const common = {
    id,
    class: ["input", field.name.endsWith("username") ? null : "input--mono"],
    name: field.name,
    disabled: field.locked,
  };
  let control;
  if (choices.length) {
    control = h(
      "select",
      common,
      choices.map((choice) => h("option", { value: choice, selected: choice === initial }, choice)),
    );
  } else {
    control = h("input", {
      ...common,
      type: isNumeric(field) ? "number" : "text",
      step: isNumeric(field) ? (field.step ?? "any") : null,
      min: isNumeric(field) ? field.min : null,
      max: isNumeric(field) ? field.max : null,
      value: initial,
      placeholder: placeholderOf(field),
      autocomplete: "off",
      spellcheck: "false",
    });
  }
  let overridden = false;
  // Reset to the default: the input shows the default, and null is sent with Save changes
  let cleared = false;
  // A host or URL is often longer than its input: the tooltip shows all of it, as shown (a password masked).
  const showsTooltip = control.tagName === "INPUT" && isHostField(field.name);
  const markChanged = () => {
    control.classList.toggle("input--changed", !overridden && (cleared || control.value !== initial));
    if (showsTooltip) {
      control.title = control.value;
    }
  };
  // Typing a value takes back a reset
  const typed = () => {
    cleared = false;
    showReset();
  };
  control.addEventListener("input", typed);
  control.addEventListener("change", typed);
  control.addEventListener("input", markChanged);
  control.addEventListener("change", markChanged);
  if (control.step === "any") {
    control.addEventListener("keydown", (event) => {
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        control.value = String(
          stepWhole(control.value, event.key === "ArrowUp" ? 1 : -1, field.min, field.max, field.default),
        );
        control.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  }
  const errors = errorsSlot();
  const label = labelRow(field, id);
  const hint = field.locked ? lockedNote(field) : field.help ? h("span", { class: "field__hint" }, field.help) : null;
  const note = overrideNote(field.name);
  const defaultText = displayText(field.default);
  const resetNote = h(
    "span",
    { class: "admin-applied", role: "status", hidden: true },
    "Reset to the default. It is applied with Save changes.",
  );
  const resetButton = h(
    "button",
    {
      type: "button",
      class: "admin-reset",
      title: defaultText ? `Use the default ${defaultText} again` : "Use the default again",
      on: {
        click: () => {
          restore(defaultText);
          cleared = true;
          showReset();
          markChanged();
        },
      },
    },
    "Reset to default",
  );
  // Only a value set on this page can be reset; not while it is replaced or reset already
  function showReset() {
    resetButton.hidden = field.locked || field.source !== "ui" || overridden || cleared;
    resetNote.hidden = !cleared;
  }
  label.el.insertBefore(resetButton, label.el.lastChild);
  showReset();
  markChanged();
  // Shows the value taken from another field (text) and locks the input, or restores the own value (null).
  const setOverride = (text) => {
    overridden = text !== null;
    cleared = false;
    control.disabled = field.locked || overridden;
    control.value = overridden ? text : initial;
    label.setSource(overridden ? "host" : field.source);
    showReset();
    if (hint) {
      hint.hidden = overridden;
    }
    note.hidden = !overridden;
    markChanged();
  };
  // The input event updates the fields linked to a host (linkHostCredentials) and the changed mark.
  const restore = (text) => {
    control.value = text;
    control.dispatchEvent(new Event("input", { bubbles: true }));
  };
  // A host or URL spans the whole line of its section
  const el = h(
    "div",
    {
      class: ["field", "admin-field", isHostField(field.name) ? "admin-field--wide" : null],
      dataset: { field: field.name },
    },
    label.el,
    control,
    hint,
    note,
    resetNote,
    errors.el,
  );
  return {
    name: field.name,
    field,
    control,
    el,
    changed: () => !field.locked && !overridden && (cleared || control.value !== initial),
    value: () => (cleared ? null : parseValue(field, control.value)),
    showErrors: (messages) => errors.show(control, messages),
    setOverride,
    snapshot: () => control.value,
    restore,
    reset: () => restore(initial),
    markUpdated: (user) => markUpdated(el, user),
  };
}

function secretControl(field, id) {
  // staged: undefined = unchanged, a string = new password, null = cleared
  let staged;
  const input = h("input", {
    id,
    class: ["input", "input--mono", "admin-secret__input"],
    type: "password",
    name: field.name,
    autocomplete: "new-password",
    disabled: field.locked,
    placeholder: field.is_set ? MASK : "Not set",
    aria: { label: field.locked ? `${field.label}, set by the environment` : field.label },
  });
  const note = h("span", { class: "admin-applied", role: "status", hidden: true });
  // Show a staged password (a string), a staged removal (null) or nothing staged (undefined).
  const stage = (value) => {
    staged = value;
    input.value = "";
    if (value === undefined) {
      input.placeholder = field.is_set ? MASK : "Not set";
      clearButton.hidden = !field.locked && field.source !== "ui";
      note.hidden = true;
    } else {
      input.placeholder = value === null ? "Not set" : MASK;
      clearButton.hidden = value === null;
      note.hidden = false;
      note.textContent =
        value === null
          ? "Password cleared. It is removed with Save changes."
          : "New password applied. It is stored with Save changes.";
    }
    applyButton.hidden = true;
  };
  const apply = () => {
    if (input.value) {
      stage(input.value);
    }
  };
  const applyButton = h(
    "button",
    {
      type: "button",
      class: "admin-secret__apply",
      title: "Apply new password (Enter)",
      aria: { label: "Apply new password" },
      hidden: true,
      on: { click: apply },
    },
    icon("check"),
  );
  const clearButton = h(
    "button",
    {
      type: "button",
      class: "button admin-secret__clear",
      disabled: field.locked,
      title: field.locked ? `Set by ${field.env_var}, cannot be cleared here` : "Remove the stored password",
      aria: field.locked ? { disabled: "true" } : null,
      hidden: !field.locked && field.source !== "ui",
      on: { click: () => stage(null) },
    },
    "Clear",
  );
  input.addEventListener("input", () => {
    applyButton.hidden = input.value === "";
    note.hidden = true;
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      apply();
    }
  });
  const errors = errorsSlot();
  const label = labelRow(field, id);
  const locked = field.locked ? lockedNote(field) : null;
  const override = overrideNote(field.name);
  let overridden = false;
  // Locks the input while the password is taken from another field (text is the placeholder, MASK or "Not set").
  // Staged and typed passwords are dropped either way.
  const setOverride = (text) => {
    overridden = text !== null;
    staged = undefined;
    input.value = "";
    input.disabled = field.locked || overridden;
    input.placeholder = overridden ? text : field.is_set ? MASK : "Not set";
    applyButton.hidden = true;
    clearButton.hidden = overridden || (!field.locked && field.source !== "ui");
    note.hidden = true;
    label.setSource(overridden ? "host" : field.source);
    if (locked) {
      locked.hidden = overridden;
    }
    override.hidden = !overridden;
  };
  const el = h(
    "div",
    { class: "field admin-field", dataset: { field: field.name } },
    label.el,
    h("div", { class: "admin-secret" }, h("div", { class: "admin-secret__wrap" }, input, applyButton), clearButton),
    locked,
    override,
    note,
    errors.el,
  );
  const restore = ({ typed, staged: value }) => {
    stage(value);
    input.value = typed;
    applyButton.hidden = typed === "";
  };
  return {
    name: field.name,
    field,
    control: input,
    el,
    // A typed but not yet applied password counts, too: it is applied with Save changes.
    changed: () => !field.locked && !overridden && (input.value !== "" || staged !== undefined),
    value: () => (input.value !== "" ? input.value : staged),
    showErrors: (messages) => errors.show(input, messages),
    setOverride,
    overridden: () => overridden,
    snapshot: () => ({ typed: input.value, staged }),
    restore,
    reset: () => restore({ typed: "", staged: undefined }),
    markUpdated: (user) => markUpdated(el, user),
  };
}

/** The controller of one field. */
export function fieldControl(field) {
  const id = `setting-${field.name}`;
  return field.is_secret ? secretControl(field, id) : plainControl(field, id);
}

/**
 * Lock the controls whose values are replaced by the parts of the host control (see HOST_CREDENTIALS), also while the
 * host is typed. The username shows the user of the URI, the password MASK (or "Not set" if a MongoDB URI without a
 * password replaces it), the database name that of the URL.
 */
export function linkHostCredentials(controls) {
  const byName = (name) => controls.find((control) => control.name === name);
  for (const [hostName, { fields, parse }] of Object.entries(HOST_CREDENTIALS)) {
    const host = byName(hostName);
    if (!host) {
      continue;
    }
    const targets = Object.entries(fields).map(([part, name]) => [part, byName(name)]);
    const update = () => {
      const overrides = parse(host.control.value);
      for (const [part, target] of targets) {
        target?.setOverride(overrides[part]);
      }
    };
    host.control.addEventListener("input", update);
    update();
  }
}

/**
 * The password controls that have to be entered again because a setting of their server (`sent_to`) is changed: the
 * server refuses to send a stored password, or one set in the environment, to another server without it
 * (service.validation). Not a password that is not set, is changed or cleared here, or is replaced by the host URI.
 */
export function passwordsToEnter(controls) {
  const byName = (name) => controls.find((control) => control.name === name);
  const needed = (control) => {
    const { sent_to: destinations, is_set: isSet, source } = control.field;
    return (
      Boolean(destinations) &&
      isSet &&
      (source === "ui" || source === "environment") &&
      !control.changed() &&
      !control.overridden() &&
      destinations.some((name) => byName(name)?.changed())
    );
  };
  return controls.filter(needed);
}

/** The changed values of some controllers as {name: value}. */
export function changedValues(controls) {
  return Object.fromEntries(
    controls.filter((control) => control.changed()).map((control) => [control.name, control.value()]),
  );
}
