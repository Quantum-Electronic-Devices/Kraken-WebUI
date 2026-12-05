/**
 * The fields of the service settings page, generated from `GET /api/service/settings/` (service.effective.describe).
 *
 * Every field returns a controller {name, field, el, changed(), value(), showErrors(messages), setOverride(text)}.
 * `value()` is the value sent with `PATCH settings/`: a string or number sets the field, null clears it (the default
 * is used again). `setOverride(text)` locks the field while another field replaces its value (the credentials in the
 * host URI replace the username and password, see `linkHostCredentials`); null unlocks it again.
 */

import { h, icon } from "../lib/dom.js";
import { lockIcon } from "./common.js";

/** Titles of the known groups. Unknown groups are shown with their `group_label` (or name), so nothing is lost. */
export const GROUPS = {
  config_db: { title: "Kraken config", subtitle: "MongoDB of the sensor daemon", testable: true },
  mqtt: { title: "MQTT broker", subtitle: "live data source", testable: true },
  web: { title: "Web interface", subtitle: "sessions and logging", testable: false },
};

/** Hints shown below the fields that have no `help` text in the API. */
export const HINTS = {
  config_db_host:
    "MongoDB connection string, mongodb:// or mongodb+srv://. Credentials in it (user:password@, percent-encoded) replace the username and password.",
  mqtt_hosts: "Comma-separated host[:port], tried in order. Default port 1883.",
  mqtt_topics: "Comma-separated MQTT filters, + and # allowed",
};

/** The username and password fields whose values are replaced by the credentials in a host field. */
export const HOST_CREDENTIALS = { config_db_host: { username: "config_db_username", password: "config_db_password" } };

/** Shown instead of a password, like service.mongo_uri.MASK. */
export const MASK = "********";

const OVERRIDE_NOTE = "Taken from the host URL. Remove the credentials from the host to set it here.";

const SOURCES = {
  environment: { label: "environment", title: "Set by an environment variable, locked here" },
  host: { label: "host URL", title: "Taken from the credentials in the host URL, locked here" },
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

function displayText(value) {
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
 * The credentials in a MongoDB connection string, found like the server does (service.mongo_uri, defensively, so that
 * unencoded special characters, which the server encodes, are allowed): {username, hasPassword}, or null without user
 * information. The user information ends at the last "@" before the "?" of the options.
 */
export function hostCredentials(host) {
  const uri = String(host ?? "").trim();
  const scheme = /^mongodb(\+srv)?:\/\//.exec(uri);
  if (!scheme) {
    return null;
  }
  const start = scheme[0].length;
  const query = uri.indexOf("?", start);
  let at = uri.lastIndexOf("@", query < 0 ? uri.length : query - 1);
  if (at < start && query >= 0 && !uri.slice(start, query).includes("/")) {
    at = uri.lastIndexOf("@"); // An unescaped "?" in the password
  }
  if (at < start) {
    return null;
  }
  const userinfo = uri.slice(start, at);
  const colon = userinfo.indexOf(":");
  return { username: decodeUserinfo(colon < 0 ? userinfo : userinfo.slice(0, colon)), hasPassword: colon >= 0 && colon < userinfo.length - 1 };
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

function overrideNote() {
  return h("span", { class: "field__hint admin-override", hidden: true }, OVERRIDE_NOTE);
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

function plainControl(field, id) {
  const initial = displayText(field.value);
  const choices = field.choices ?? [];
  // Names are typed like prose; hosts, numbers and topics are shown in the monospace font.
  const common = { id, class: ["input", field.name.endsWith("username") ? null : "input--mono"], name: field.name, disabled: field.locked };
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
      placeholder: field.default === null || field.default === undefined ? "Not set" : String(field.default),
      autocomplete: "off",
      spellcheck: "false",
    });
  }
  let overridden = false;
  const markChanged = () => control.classList.toggle("input--changed", !overridden && control.value !== initial);
  control.addEventListener("input", markChanged);
  control.addEventListener("change", markChanged);
  const errors = errorsSlot();
  const label = labelRow(field, id);
  const hint = field.locked ? lockedNote(field) : field.help || HINTS[field.name] ? h("span", { class: "field__hint" }, field.help || HINTS[field.name]) : null;
  const note = overrideNote();
  // Shows the value taken from another field (text) and locks the input, or restores the own value (null).
  const setOverride = (text) => {
    overridden = text !== null;
    control.disabled = field.locked || overridden;
    control.value = overridden ? text : initial;
    label.setSource(overridden ? "host" : field.source);
    if (hint) {
      hint.hidden = overridden;
    }
    note.hidden = !overridden;
    markChanged();
  };
  return {
    name: field.name,
    field,
    control,
    el: h("div", { class: "field admin-field", dataset: { field: field.name } }, label.el, control, hint, note, errors.el),
    changed: () => !field.locked && !overridden && control.value !== initial,
    value: () => parseValue(field, control.value),
    showErrors: (messages) => errors.show(control, messages),
    setOverride,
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
  const apply = () => {
    if (!input.value) {
      return;
    }
    staged = input.value;
    input.value = "";
    input.placeholder = MASK;
    applyButton.hidden = true;
    clearButton.hidden = false;
    note.hidden = false;
    note.textContent = "New password applied. It is stored with Save changes.";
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
      on: {
        click: () => {
          staged = null;
          input.value = "";
          input.placeholder = "Not set";
          applyButton.hidden = true;
          clearButton.hidden = true;
          note.hidden = false;
          note.textContent = "Password cleared. It is removed with Save changes.";
        },
      },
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
  const override = overrideNote();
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
  return {
    name: field.name,
    field,
    control: input,
    el: h(
      "div",
      { class: "field admin-field", dataset: { field: field.name } },
      label.el,
      h("div", { class: "admin-secret" }, h("div", { class: "admin-secret__wrap" }, input, applyButton), clearButton),
      locked,
      override,
      note,
      errors.el,
    ),
    // A typed but not yet applied password counts, too: it is applied with Save changes.
    changed: () => !field.locked && !overridden && (input.value !== "" || staged !== undefined),
    value: () => (input.value !== "" ? input.value : staged),
    showErrors: (messages) => errors.show(input, messages),
    setOverride,
  };
}

/** The controller of one field. */
export function fieldControl(field) {
  const id = `setting-${field.name}`;
  return field.is_secret ? secretControl(field, id) : plainControl(field, id);
}

/**
 * Lock the username and password controls while the host control holds a URI with credentials (see
 * HOST_CREDENTIALS), also while the host is typed. The username shows the user of the URI, the password MASK (or
 * "Not set" without a password in the URI).
 */
export function linkHostCredentials(controls) {
  const byName = (name) => controls.find((control) => control.name === name);
  for (const [hostName, targets] of Object.entries(HOST_CREDENTIALS)) {
    const host = byName(hostName);
    if (!host) {
      continue;
    }
    const username = byName(targets.username);
    const password = byName(targets.password);
    const update = () => {
      const credentials = hostCredentials(host.control.value);
      username?.setOverride(credentials ? credentials.username : null);
      password?.setOverride(credentials ? (credentials.hasPassword ? MASK : "Not set") : null);
    };
    host.control.addEventListener("input", update);
    update();
  }
}

/** The changed values of some controllers as {name: value}. */
export function changedValues(controls) {
  return Object.fromEntries(controls.filter((control) => control.changed()).map((control) => [control.name, control.value()]));
}
