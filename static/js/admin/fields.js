/**
 * The fields of the service settings page, generated from `GET /api/service/settings/` (service.effective.describe).
 *
 * Every field returns a controller {name, field, el, changed(), value(), showErrors(messages)}. `value()` is the
 * value sent with `PATCH settings/`: a string or number sets the field, null clears it (the default is used again).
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
  config_db_host: "MongoDB connection string, mongodb:// or mongodb+srv://",
  mqtt_hosts: "Comma-separated host[:port], tried in order. Default port 1883.",
  mqtt_topics: "Comma-separated MQTT filters, + and # allowed",
};

const SOURCES = {
  environment: { label: "environment", title: "Set by an environment variable, locked here" },
  ui: { label: "set here", title: "Stored by this page" },
  default: { label: "default", title: "Built-in default" },
};

/** The tag showing where the effective value comes from. */
export function sourceTag(source) {
  const info = SOURCES[source] ?? { label: source, title: source };
  return h("span", { class: ["source-tag", `source-tag--${SOURCES[source] ? source : "default"}`], title: info.title }, source === "environment" ? lockIcon() : null, info.label);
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
  return h("span", { class: "field__hint" }, "Set by ", h("span", { class: "mono" }, field.env_var), field.is_secret ? " (or its _FILE secret)" : "", ". Remove the variable to manage it here.");
}

function labelRow(field, id) {
  return h("span", { class: "admin-field__label" }, h("label", { for: id }, field.label), sourceTag(field.source));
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
    control = h("select", common, choices.map((choice) => h("option", { value: choice, selected: choice === initial }, choice)));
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
  const markChanged = () => control.classList.toggle("input--changed", control.value !== initial);
  control.addEventListener("input", markChanged);
  control.addEventListener("change", markChanged);
  const errors = errorsSlot();
  const hint = field.locked ? lockedNote(field) : field.help || HINTS[field.name] ? h("span", { class: "field__hint" }, field.help || HINTS[field.name]) : null;
  return {
    name: field.name,
    field,
    control,
    el: h("div", { class: "field admin-field", dataset: { field: field.name } }, labelRow(field, id), control, hint, errors.el),
    changed: () => !field.locked && control.value !== initial,
    value: () => parseValue(field, control.value),
    showErrors: (messages) => errors.show(control, messages),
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
    placeholder: field.is_set ? "********" : "Not set",
    aria: { label: field.locked ? `${field.label}, set by the environment` : field.label },
  });
  const note = h("span", { class: "admin-applied", role: "status", hidden: true });
  const apply = () => {
    if (!input.value) {
      return;
    }
    staged = input.value;
    input.value = "";
    input.placeholder = "********";
    applyButton.hidden = true;
    clearButton.hidden = false;
    note.hidden = false;
    note.textContent = "New password applied. It is stored with Save changes.";
  };
  const applyButton = h(
    "button",
    { type: "button", class: "admin-secret__apply", title: "Apply new password (Enter)", aria: { label: "Apply new password" }, hidden: true, on: { click: apply } },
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
  return {
    name: field.name,
    field,
    control: input,
    el: h(
      "div",
      { class: "field admin-field", dataset: { field: field.name } },
      labelRow(field, id),
      h("div", { class: "admin-secret" }, h("div", { class: "admin-secret__wrap" }, input, applyButton), clearButton),
      field.locked ? lockedNote(field) : null,
      note,
      errors.el,
    ),
    // A typed but not yet applied password counts, too: it is applied with Save changes.
    changed: () => !field.locked && (input.value !== "" || staged !== undefined),
    value: () => (input.value !== "" ? input.value : staged),
    showErrors: (messages) => errors.show(input, messages),
  };
}

/** The controller of one field. */
export function fieldControl(field) {
  const id = `setting-${field.name}`;
  return field.is_secret ? secretControl(field, id) : plainControl(field, id);
}

/** The changed values of some controllers as {name: value}. */
export function changedValues(controls) {
  return Object.fromEntries(controls.filter((control) => control.changed()).map((control) => [control.name, control.value()]));
}
