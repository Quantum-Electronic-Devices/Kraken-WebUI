/**
 * Generate an editable form from a form descriptor tree (see configdb/schema_ui.py).
 *
 * Every descriptor becomes a *control*:
 *
 *     {
 *       el,                    // the element to insert
 *       read(errors, path),    // the current value; client-side problems are pushed to `errors` as
 *                              // {path, message, control}
 *       locate(loc),           // the control matching a (pydantic) error location below this control
 *       invalid(message),      // mark the control as invalid
 *       focus(),
 *     }
 *
 * `read()` returns `undefined` for an empty optional field that does not accept null: the key is left out and the
 * server applies the default. Client-side checks are cheap only: required values (an empty string is a valid string,
 * unless the field has a minimum length, e.g. a topic), number, UUID, date and JSON syntax.
 * Nothing in here knows individual fields, apart from the hints of the presentation map (present.js).
 */

import { h, warningIcon } from "../lib/dom.js";
import { hostAddress, sensorHostAddress } from "../lib/format.js";
import { naturalCompare } from "../lib/sort.js";
import { ARGS_FIELD, CHANNEL_LIST, FUNCTION_FIELD, FUNCTION_LIST, channelLabel, functionText } from "./channels.js";
import { SCALAR_WIDGETS, editableFields, initialValue, isComposite } from "./descriptors.js";
import { hintParts } from "./hints.js";
import { integerError, jsonIntegerError } from "./integers.js";
import { RUNTIME_HOST_DRIVERS } from "./sensors.js";
import { UNASSIGNED_WARNING, isUnassigned, nodeDisplay } from "./nodes.js";
import {
  FIELD_EXAMPLES,
  FIRST_FIELDS,
  MONO_FIELDS,
  MULTILINE_FIELDS,
  WIDE_FIELDS,
  fieldTitle,
  fieldTooltip,
  fieldsetSub,
  fillTooltip,
  listLabels,
  fieldUnit,
  liveHint,
  mapLabels,
} from "./present.js";

const UUID_PATTERN = /^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$/i;
const OTHER = "__other__";
const MONO_WIDGETS = new Set(["uuid", "datetime", "int-or-string", "integer", "number"]);
const FOCUSABLE = "input, select, textarea";
// Keys of a document that are managed by the server and never sent back: the validation errors, the revision and
// whether the sensor data database was available.
const SERVER_KEYS = new Set(["_invalid", "_revision", "_data_db"]);
let lastId = 0;

function nextId() {
  lastId += 1;
  return `cfg-${lastId}`;
}

/** The value of an empty input: null if allowed, left out if optional, otherwise an error. */
function emptyResult(desc) {
  if (desc.nullable) {
    return [desc.has_default && desc.default === "" ? "" : null, null];
  }
  if (!desc.required) {
    // An empty string default (an empty unit) is kept as it is, so that the document does not change
    return [desc.has_default && desc.default === "" ? "" : undefined, null];
  }
  return ["", "This field is required"];
}

/** Show an error message below an input and mark it invalid. */
function markInput(input, container, message) {
  input.setAttribute("aria-invalid", "true");
  container.append(h("span", { class: "field__error" }, message));
}

/** Mark a group (fieldset, list item, map entry) as invalid, with a message below `anchor`. */
function markGroup(el, anchor, message) {
  el.classList.add("fieldset--invalid");
  anchor.after(h("p", { class: "field__error config-group-error" }, message));
}

function inputText(value) {
  return value === null || value === undefined ? "" : String(value);
}

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

// ---- Scalar widgets: each returns {input, read() -> [value, error or null]} and optionally wrapper, extra, target(),
// wide (spans two cells in a list item or map entry) and bindLabel(label) (the widget points the label to its input)

/** The [value, error] of a text that is a whole number. */
function readInteger(text) {
  const error = integerError(text);
  return [error ? text : Number(text), error];
}

const PARSERS = {
  integer: (text) => (/^[-+]?\d+$/.test(text) ? readInteger(text) : [text, "Not an integer"]),
  number: (text) => (Number.isFinite(Number(text)) ? [Number(text), null] : [text, "Not a number"]),
  "int-or-string": (text) => (/^-?\d+$/.test(text) ? readInteger(text) : [text, null]),
  uuid: (text) => (UUID_PATTERN.test(text) ? [text, null] : [text, "Not a valid UUID"]),
  datetime: (text) => (Number.isNaN(Date.parse(text)) ? [text, "Not a valid ISO 8601 date-time"] : [text, null]),
  text: (text, raw) => [raw, null],
};

/**
 * A unit in the input box: "in <name>" as the placeholder while it is empty, the symbol behind the value otherwise
 * (CSS, see .input-unit).
 */
function withUnit(widget, unit) {
  widget.input.setAttribute("placeholder", `in ${unit.name}`);
  const measure = h("span", { class: "input-unit__measure" });
  const overlay = h(
    "span",
    { class: "input-unit__overlay", aria: { hidden: "true" } },
    measure,
    h("span", { class: "input-unit__suffix" }, ` ${unit.symbol}`),
  );
  const wrapper = h("span", { class: "input-unit" }, widget.input, overlay);
  // The suffix follows the value: an invisible copy of the value pushes it to the right place
  const follow = () => {
    measure.textContent = widget.input.value;
  };
  follow();
  widget.input.addEventListener("input", follow);
  return { ...widget, wrapper };
}

function textInput(desc, value, opts) {
  const multiline = opts.topLevel && MULTILINE_FIELDS.has(desc.name);
  const mono = MONO_FIELDS.has(desc.name) || MONO_WIDGETS.has(desc.widget);
  const attrs = { id: opts.id, class: ["input", mono && "input--mono"], name: opts.path };
  const input = multiline ? h("textarea", { ...attrs, rows: 2 }) : h("input", { ...attrs, type: "text" });
  input.value = inputText(value);
  const inputModes = { integer: "numeric", number: "decimal" };
  if (inputModes[desc.widget]) {
    input.setAttribute("inputmode", inputModes[desc.widget]);
  }
  if (desc.nullable && desc.widget !== "text") {
    input.setAttribute("placeholder", "none");
  } else if (desc.widget === "datetime") {
    input.setAttribute("placeholder", "2026-01-31T12:00:00Z");
  } else if (Object.hasOwn(FIELD_EXAMPLES, desc.name)) {
    input.setAttribute("placeholder", FIELD_EXAMPLES[desc.name]);
  }
  const read = () => {
    if (input.value.trim() !== "") {
      return PARSERS[desc.widget](input.value.trim(), input.value);
    }
    // An empty string is a valid value of a required string, unless it must not be empty (a topic, a driver)
    const mayBeEmpty = !(desc.constraints?.minLength > 0);
    return desc.widget === "text" && desc.required && !desc.nullable && mayBeEmpty
      ? [input.value, null]
      : emptyResult(desc);
  };
  return { input, read };
}

/** A <select>. `entries` are [option value, label, value]; the option value "" is the empty choice. */
function selectInput(desc, value, opts, entries) {
  const select = h("select", { id: opts.id, class: "input", name: opts.path });
  const empty = value === null || value === undefined || value === "";
  const all =
    empty || entries.some((entry) => same(entry[2], value))
      ? entries
      : [...entries, ["unknown", `${JSON.stringify(value)} (unknown)`, value]];
  for (const [optionValue, label] of all) {
    select.append(h("option", { value: optionValue }, label));
  }
  const selected = all.find((entry) => same(entry[2], value)) ?? all[0];
  select.value = selected[0];
  const read = () => {
    const entry = all.find((item) => item[0] === select.value);
    return entry[0] === "" ? emptyResult(desc) : [entry[2], null];
  };
  return { input: select, read };
}

function choiceInput(desc, value, opts) {
  const entries = desc.choices.map((choice, index) => [String(index), String(choice), choice]);
  if (desc.nullable || !desc.required) {
    entries.unshift(["", "—", null]);
  }
  return selectInput(desc, value, opts, entries);
}

/** The name of a document in a reference dropdown: its label, else its id. */
const referenceName = (doc) => doc.label || doc.id;

/**
 * The text of a choice in a reference dropdown: a host with its address, e.g. "Bench 2 · 192.0.2.3:5025" or
 * "Bench 3 · board 0 · pad 5".
 */
function referenceText(doc) {
  const name = referenceName(doc);
  if (!doc.hostname) {
    const board = sensorHostAddress({ board: doc.board });
    return board ? `${name} · ${board} · pad ${doc.pad}` : name;
  }
  const address = doc.port === null || doc.port === undefined ? doc.hostname : hostAddress(doc.hostname, doc.port);
  return `${name} · ${address}`;
}

/**
 * Whether a document can be chosen in a reference dropdown. Hosts whose sensors are found at runtime (Tinkerforge,
 * LabNode) take no sensor config with a host, so they are not offered, unless the value already names one.
 */
function referenceOffered(desc, doc, value) {
  return desc.reference !== "hosts" || !RUNTIME_HOST_DRIVERS.has(doc.driver) || doc.id === value;
}

function referenceInput(desc, value, opts, ctx) {
  const documents = (ctx.references[desc.reference] ?? [])
    .filter((doc) => referenceOffered(desc, doc, value))
    .sort((a, b) => naturalCompare(referenceName(a), referenceName(b)));
  const entries = [["", desc.nullable ? "— none —" : "Select …", null]];
  for (const doc of documents) {
    entries.push([doc.id, referenceText(doc), doc.id]);
  }
  return selectInput(desc, value, opts, entries);
}

/** The Kraken node of a host: "Any node", one of the known nodes, or "Other…" with a free UUID. */
function nodeInput(desc, value, opts, ctx) {
  const select = h("select", { id: opts.id, class: "input", name: opts.path });
  let ids = [];
  /**
   * Fill the options with the nodes of `ctx.nodeIds` and their current names: the named nodes in the natural order of
   * the names (the UUID breaks ties), then the nodes without a known label (shown by their short id) by UUID.
   */
  const fill = () => {
    const nodes = [...new Set(ctx.nodeIds)]
      .filter((id) => !isUnassigned(id))
      .map((id) => ({ id, display: nodeDisplay(id) }))
      .sort(
        (a, b) =>
          Number(b.display.named) - Number(a.display.named) ||
          (a.display.named ? naturalCompare(a.display.text, b.display.text) : 0) ||
          naturalCompare(a.id, b.id),
      );
    ids = nodes.map((node) => node.id);
    const options = nodes.map(({ id, display }) =>
      h("option", { value: id, title: display.title }, `${display.text} · ${id}`),
    );
    select.replaceChildren(h("option", { value: "" }, "Any node"), ...options, h("option", { value: OTHER }, "Other…"));
  };
  fill();
  const other = h("input", {
    type: "text",
    class: "input input--mono",
    placeholder: "UUID of the Kraken node",
    aria: { label: `${fieldTitle(desc)} UUID` },
  });
  const warning = warningIcon(UNASSIGNED_WARNING);
  const selectBox = h("span", { class: "config-node-field" }, select);
  const otherBox = h("span", { class: "config-node-field" }, other);
  const assigned = !isUnassigned(value);
  const listed = ids.includes(value);
  select.value = !assigned ? "" : listed ? value : OTHER;
  other.value = assigned && !listed ? value : "";
  // The warning sits inside the box that lacks the UUID: "Any node", or an empty "Other…" field.
  const sync = () => {
    const isOther = select.value === OTHER;
    otherBox.hidden = !isOther;
    warning.hidden = isOther ? other.value.trim() !== "" : select.value !== "";
    (isOther ? otherBox : selectBox).append(warning);
  };
  select.addEventListener("change", sync);
  other.addEventListener("input", sync);
  sync();
  const read = () => {
    if (select.value === "") {
      return [desc.has_default ? desc.default : null, null];
    }
    if (select.value !== OTHER) {
      return [select.value, null];
    }
    return PARSERS.uuid(other.value.trim());
  };
  const target = () => (select.value === OTHER ? other : select);
  // The nodes changed (names, new nodes): update the options, keeping the chosen node. A chosen node that is no longer
  // listed moves to "Other…", one typed into "Other…" is picked from the list once it is listed.
  const refresh = () => {
    const wasOther = select.value === OTHER;
    const chosen = wasOther ? other.value.trim() : select.value;
    fill();
    const listed = chosen === "" ? undefined : ids.find((id) => id.toLowerCase() === chosen.toLowerCase());
    if (listed) {
      select.value = listed;
      other.value = "";
    } else if (chosen !== "") {
      select.value = OTHER;
      other.value = chosen;
    } else {
      select.value = wasOther ? OTHER : "";
    }
    sync();
  };
  ctx.nodeSelects?.add({ el: select, refresh });
  return { input: select, wrapper: selectBox, extra: otherBox, read, target };
}

/**
 * The UUID of the device of a new config (`hint: "device-uuid"`, e.g. a LabNode): one of the devices found without a
 * config (`ctx.devices`, [{uuid, uid, text}]) or "Other…" with a free UUID. A listed device gives the UID as well, see
 * lockDeviceUid().
 */
function deviceInput(desc, value, opts, ctx) {
  const select = h("select", { id: opts.id, class: "input", name: opts.path });
  const fill = () => {
    const options = ctx.devices.map((device) => h("option", { value: device.uuid }, `${device.text} · ${device.uuid}`));
    select.replaceChildren(h("option", { value: "" }, "Select …"), ...options, h("option", { value: OTHER }, "Other…"));
  };
  const other = h("input", {
    type: "text",
    class: "input input--mono",
    placeholder: "UUID of the device",
    aria: { label: `${fieldTitle(desc)} UUID` },
  });
  const otherBox = h("span", { class: "config-node-field" }, other);
  const find = (uuid) => ctx.devices.find((device) => device.uuid.toLowerCase() === uuid.toLowerCase());
  /** Choose `uuid`: from the list if it is listed, typed into "Other…" otherwise. */
  const choose = (uuid, wasOther) => {
    fill();
    const listed = uuid === "" ? undefined : find(uuid);
    select.value = listed ? listed.uuid : uuid !== "" || wasOther ? OTHER : "";
    other.value = listed ? "" : uuid;
    otherBox.hidden = select.value !== OTHER;
    ctx.onDevice(listed ?? null);
  };
  choose(typeof value === "string" ? value : "", false);
  select.addEventListener("change", () => {
    otherBox.hidden = select.value !== OTHER;
    ctx.onDevice(select.value === OTHER || select.value === "" ? null : find(select.value));
  });
  const read = () => {
    if (select.value === "") {
      return ["", "This field is required"];
    }
    return select.value === OTHER ? PARSERS.uuid(other.value.trim()) : [select.value, null];
  };
  const target = () => (select.value === OTHER ? other : select);
  // The devices changed: keep the chosen one; it moves to "Other…" when it is no longer listed
  const refresh = () => choose(select.value === OTHER ? other.value.trim() : select.value, select.value === OTHER);
  ctx.deviceSelects.add({ el: select, refresh });
  return { input: select, wrapper: h("span", { class: "config-node-field" }, select), extra: otherBox, read, target };
}

/**
 * The function of a function call of `on_connect` (`opts.deviceFunction`, see config/channels.js): a text input, or a
 * select of the functions of the device type while it is known (`ctx.channels`). The text input stays the value: the
 * select writes to it, its "Other…" shows it to enter another name. A name the device type does not list stays
 * selectable. The parameters of the chosen function are shown below, for the kwargs.
 */
function functionInput(desc, value, opts, ctx) {
  const text = textInput(desc, value, opts);
  const { input } = text;
  const select = h("select", { id: nextId(), class: "input input--mono", name: `${opts.path}.choice` });
  const inputBox = h("span", { class: "config-node-field" }, input);
  const signature = h("span", { class: "field__hint config-signature" });
  let label = null;
  const functions = () => ctx.channels?.functions ?? [];
  const target = () => (select.hidden || select.value === OTHER ? input : select);
  const showSignature = () => {
    const found = select.hidden ? null : functionText(input.value.trim(), functions());
    signature.hidden = !found;
    signature.textContent = found ?? "";
  };
  const sync = () => {
    inputBox.hidden = target() === select;
    if (label) {
      label.htmlFor = target().id;
    }
    showSignature();
  };
  /**
   * Show the select while the functions are listed, choosing the current name ("Select …" while it is empty, "Other…"
   * while another one is entered).
   */
  const refresh = (wasOther) => {
    const names = functions().map((item) => item.name);
    select.hidden = names.length === 0;
    const current = input.value.trim();
    const empty = current === "" && !wasOther;
    // A name the device type does not list stays selectable, unless it is being entered in "Other…"
    const extra = current !== "" && !names.includes(current) && !wasOther ? [current] : [];
    select.replaceChildren(
      ...(empty ? [h("option", { value: "" }, "Select …")] : []),
      ...[...names, ...extra].map((name) => h("option", { value: name }, name)),
      h("option", { value: OTHER }, "Other…"),
    );
    select.value = empty || names.includes(current) || extra.length ? current : OTHER;
    sync();
  };
  select.addEventListener("change", () => {
    if (select.value !== OTHER) {
      input.value = select.value;
    }
    sync();
  });
  input.addEventListener("input", showSignature);
  refresh(false);
  ctx.functionFields.add({ el: select, refresh: () => refresh(!select.hidden && select.value === OTHER) });
  return {
    ...text,
    wrapper: h("span", { class: "config-function" }, select, inputBox),
    extra: signature,
    target,
    wide: true,
    bindLabel: (element) => {
      label = element;
      sync();
    },
  };
}

function jsonInput(desc, value, opts) {
  const multiline = opts.topLevel;
  const attrs = { id: opts.id, class: "input input--mono", name: opts.path, spellcheck: "false" };
  const input = multiline ? h("textarea", { ...attrs, rows: 4 }) : h("input", { ...attrs, type: "text" });
  input.value = value === undefined ? "" : JSON.stringify(value, null, multiline ? 2 : undefined);
  const read = () => {
    if (input.value.trim() === "") {
      return emptyResult(desc);
    }
    try {
      const parsed = JSON.parse(input.value);
      const error = jsonIntegerError(input.value);
      return [error ? input.value : parsed, error];
    } catch (error) {
      return [input.value, `Invalid JSON: ${error.message}`];
    }
  };
  return { input, read };
}

/** Whether a value of `args` holds arguments, i.e. is neither missing, null nor an empty list. */
const hasArgs = (value) => value !== undefined && value !== null && !same(value, []);

/**
 * The positional arguments that a function call of `on_connect` was stored with (`opts.deviceArgs`): the device
 * libraries take the arguments by name only, so they cannot be saved. They are shown to be moved to the kwargs. The
 * emptied field is left out.
 */
function argsInput(desc, value, opts) {
  const widget = jsonInput(desc, value, opts);
  const read = () => {
    const [args, message] = widget.read();
    if (!hasArgs(args)) {
      return [undefined, null];
    }
    return [args, message ?? "Move the arguments to kwargs and empty this field"];
  };
  return { ...widget, read };
}

/** A text input that suggests the known values of a field that other fields depend on, e.g. the driver of a host. */
function suggestInput(desc, value, opts) {
  const text = textInput(desc, value, opts);
  const list = h(
    "datalist",
    { id: nextId() },
    Object.keys(desc.by_value).map((known) => h("option", { value: known })),
  );
  text.input.setAttribute("list", list.id);
  return { ...text, extra: list };
}

function checkboxControl(desc, value, opts) {
  const input = h("input", { type: "checkbox", id: opts.id, name: opts.path });
  input.checked = Boolean(value);
  const el = h(
    "div",
    { class: "config-field config-field--checkbox" },
    h("label", { class: "checkbox", for: opts.id, title: fieldTooltip(desc, opts.parent) }, input, fieldTitle(desc)),
  );
  const control = {
    el,
    read: () => input.checked,
    locate: () => control,
    invalid: (message) => markInput(input, el, message),
    focus: () => input.focus(),
  };
  return control;
}

function scalarWidget(desc, value, opts, ctx) {
  if (opts.deviceFunction) {
    return functionInput(desc, value, opts, ctx);
  }
  if (opts.deviceArgs) {
    return argsInput(desc, value, opts);
  }
  if (desc.hint === "kraken-node-id") {
    return nodeInput(desc, value, opts, ctx);
  }
  if (desc.hint === "device-uuid") {
    return deviceInput(desc, value, opts, ctx);
  }
  if (desc.widget === "select") {
    return choiceInput(desc, value, opts);
  }
  if (desc.widget === "reference") {
    return referenceInput(desc, value, opts, ctx);
  }
  if (desc.widget === "json") {
    return jsonInput(desc, value, opts);
  }
  if (desc.by_value) {
    return suggestInput(desc, value, opts);
  }
  const unit = fieldUnit(desc);
  return unit ? withUnit(textInput(desc, value, opts), unit) : textInput(desc, value, opts);
}

/**
 * A single value: a label with title and hint, the input, the description and (later) an error message. The field may
 * depend on another one: `setUse({required, unused})` makes it required, or hides it and gives it its initial value.
 */
function scalarControl(described, value, opts, ctx) {
  const desc = { ...described }; // changed by setUse()
  if (desc.widget === "checkbox") {
    return checkboxControl(desc, value, opts);
  }
  const widget = scalarWidget(desc, value, opts, ctx);
  const hint = h("span", { class: "field__hint" });
  const live = liveHint(ctx.slug, desc);
  const updateHint = () => {
    const parts = hintParts(desc, {
      compact: !opts.topLevel,
      unique: opts.topLevel && ctx.unique.has(desc.name),
      uniqueAmong: ctx.uniqueAmong,
    });
    // "required" in red, see .field__required
    const items = parts.map((part) => [part === "required" ? h("span", { class: "field__required" }, part) : part]);
    const extra = live ? live(widget.input.value) : [];
    if (extra.length) {
      items.push(extra);
    }
    hint.replaceChildren(...items.flatMap((item, index) => (index ? [" · ", ...item] : item)));
  };
  updateHint();
  if (live) {
    widget.input.addEventListener("input", updateHint);
  }
  const wide = widget.wide || WIDE_FIELDS.has(desc.name) || (opts.topLevel && desc.widget === "json");
  const wideClass = wide && (opts.topLevel ? "form-grid__wide" : "config-span-2");
  const label = h(
    "label",
    { class: "config-field__label", for: opts.id },
    h("span", { class: "config-field__title" }, fieldTitle(desc)),
    " ",
    hint,
  );
  widget.bindLabel?.(label);
  const description = desc.description ? h("span", { class: "field__hint" }, desc.description) : null;
  const el = h(
    "div",
    { class: ["field", "config-field", wideClass], title: fieldTooltip(desc, opts.parent) },
    label,
    widget.wrapper ?? widget.input,
    widget.extra,
    description,
  );
  const target = widget.target ?? (() => widget.input);
  const { placeholder } = widget.input;
  let hidden = false;
  const control = {
    el,
    setUse({ required, unused }) {
      hidden = unused;
      el.classList.toggle("config-field--unused", unused);
      desc.required = described.required || required;
      desc.nullable = described.nullable && !required;
      widget.input.placeholder = required ? "" : placeholder;
      updateHint();
    },
    read: (errors, path) => {
      if (hidden) {
        return initialValue(described);
      }
      const [result, message] = widget.read();
      if (message) {
        errors.push({ path, message, control });
      }
      return result;
    },
    locate: () => control,
    invalid: (message) => markInput(target(), el, message),
    focus: () => target().focus(),
  };
  return control;
}

// ---- Composite widgets ----

function legend(title, sub, tooltip) {
  const head = h("legend", {}, title, sub ? h("span", { class: "config-legend__sub" }, sub) : null);
  if (tooltip) {
    // Filled in when the mouse enters, so that e.g. the interval is the current one
    const fill = () => {
      const form = head.closest("form");
      head.title = fillTooltip(tooltip, (name) => form?.elements.namedItem(name)?.value);
    };
    fill();
    head.addEventListener("mouseenter", fill);
  }
  return head;
}

/** A nullable fieldset, list or map gets a "set" checkbox in its legend. Returns isSet() (always true otherwise). */
function nullToggle(desc, value, head, body) {
  if (!desc.nullable) {
    return () => true;
  }
  const input = h("input", { type: "checkbox", aria: { label: `Set ${fieldTitle(desc)}` } });
  input.checked = value !== null && value !== undefined;
  const sync = () => {
    body.hidden = !input.checked;
  };
  input.addEventListener("change", sync);
  sync();
  head.append(h("label", { class: "checkbox config-legend__toggle" }, input, "set"));
  return () => input.checked;
}

/** Widgets of nested groups, which span the whole row and come after the other fields of an object. */
const BLOCK_WIDGETS = new Set(["fieldset", "list", "keyed-map"]);

/**
 * The entries of `value` whose keys are not described, e.g. a typo in the raw JSON. They are kept, so that the server
 * can refuse them, instead of getting lost.
 */
function unknownKeys(desc, value) {
  const described = new Set(desc.fields.map((field) => field.name));
  return Object.fromEntries(Object.entries(value).filter(([key]) => !described.has(key) && !SERVER_KEYS.has(key)));
}

/**
 * The fields of an object descriptor, appended to `grid`. Returns {read, locate}; errors that do not match a field are
 * located at `owner`. `call` tells that the object is a function call on the device (see functionInput()): its args are
 * left out, unless it was stored with some (see argsInput()).
 */
function objectFields(desc, value, grid, ctx, owner, call = false) {
  const source = value && typeof value === "object" && !Array.isArray(value) ? value : {};
  const children = new Map();
  // Values that cannot be null first (required ones, or an optional unit next to its topic), then the other values,
  // checkboxes and the nested groups (spanning the whole row), each in the order of the schema
  const rank = (field) =>
    BLOCK_WIDGETS.has(field.widget) ? 3 : field.widget === "checkbox" ? 2 : field.nullable ? 1 : 0;
  const fields = editableFields(desc).filter(
    (field) => !call || field.name !== ARGS_FIELD || hasArgs(source[field.name]),
  );
  for (const field of fields.sort((a, b) => rank(a) - rank(b))) {
    const control = buildControl(
      field,
      Object.hasOwn(source, field.name) ? source[field.name] : initialValue(field),
      ctx,
      {
        parent: desc,
        deviceFunction: call && field.name === FUNCTION_FIELD,
        deviceArgs: call && field.name === ARGS_FIELD,
      },
    );
    children.set(field.name, control);
    grid.append(control.el);
  }
  const extras = unknownKeys(desc, source);
  const object = {
    read(errors, path) {
      const out = { ...extras };
      for (const [name, control] of children) {
        const result = control.read(errors, [...path, name]);
        if (result !== undefined) {
          out[name] = result;
        }
      }
      return out;
    },
    locate(loc) {
      const [head, ...rest] = loc;
      if (children.has(head)) {
        return children.get(head).locate(rest);
      }
      // The members of a union are tagged in the location, e.g. ["hostname", "int"]: skip the tag.
      return rest.length ? object.locate(rest) : owner;
    },
  };
  return object;
}

/** The section of a channel that is its row in the sensor data database, see configdb.datadb. */
const DATA_DB_FIELD = "database";

/** Whether a descriptor (e.g. `collection.form`) has a database section anywhere, i.e. describes a sensor. */
export function hasDataDbField(desc) {
  if (desc.name === DATA_DB_FIELD && desc.widget === "fieldset") {
    return true;
  }
  return [...(desc.fields ?? []), desc.values, desc.items].some((child) => child && hasDataDbField(child));
}

/** The status of the sensor data database while it is available (`_data_db` of a sensor). */
export const DATA_DB_AVAILABLE = Object.freeze({ available: true, configured: true, reason: null });

/**
 * Shown in the database section of a channel while the sensor data database is unavailable (`status`, see
 * DATA_DB_AVAILABLE, with an optional `text` that replaces the default, and an optional `tooltip` of the locked
 * section). Without a host, admins get a link to the settings page (`settingsUrl`, null for other users).
 */
function dataDbNote(status, settingsUrl) {
  if (status.text) {
    return h("p", { class: "field__hint config-group__note" }, status.text);
  }
  if (status.configured) {
    const reason = status.reason ? ` (${status.reason})` : "";
    const text = status.message ?? `The sensor data database is unavailable${reason}.`;
    return h("p", { class: "field__hint config-group__note" }, `${text} The database settings cannot be changed now.`);
  }
  const page = settingsUrl ? h("a", { href: settingsUrl }, "admin settings page") : "admin settings page";
  const action = settingsUrl ? "Set its host on the " : "An admin can set its host on the ";
  return h(
    "p",
    { class: "field__hint config-group__note" },
    "No sensor data database is configured. ",
    action,
    page,
    ".",
  );
}

const isPlainObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

/** The channel with the sid `sid` of a version of a document, undefined if it has none. */
function channelOf(doc, sid) {
  const channels = Array.isArray(doc?.[CHANNEL_LIST]) ? doc[CHANNEL_LIST] : [];
  return channels.find((channel) => isPlainObject(channel) && channel.sid === sid);
}

/**
 * A copy of a document with `fn(channel, pick)` applied to each of its channels, where `pick(other)` is the channel
 * with the same sid of another version of the document (or undefined).
 */
function eachChannel(target, fn) {
  if (!Array.isArray(target[CHANNEL_LIST])) {
    return { ...target };
  }
  const channels = target[CHANNEL_LIST].map((channel) =>
    isPlainObject(channel) ? fn(channel, (other) => channelOf(other, channel.sid)) : channel,
  );
  return { ...target, [CHANNEL_LIST]: channels };
}

/** Where a database section given to buildForm() was loaded from, if it was edited since: see fieldsetControl(). */
const DATA_DB_LOADED = Symbol("loaded database section");

/**
 * A copy of the document `target` with the database sections of `source`, where `source` has them (not undefined).
 * With `loaded`, the version the form was loaded with, the copied sections stay edited: they are saved, even if the
 * form is built anew with them (e.g. after raw editing).
 */
export function copyDataDb(target, source, loaded = null) {
  return eachChannel(target, (part, pick) => {
    const section = pick(source)?.[DATA_DB_FIELD];
    if (section === undefined) {
      return { ...part };
    }
    return {
      ...part,
      [DATA_DB_FIELD]:
        loaded && isPlainObject(section) ? { ...section, [DATA_DB_LOADED]: pick(loaded)?.[DATA_DB_FIELD] } : section,
    };
  });
}

/**
 * The document without its database sections: they are rows of the sensor data database, not part of the document
 * in the configuration database (the JSON preview and raw editing).
 */
export function withoutDataDb(value) {
  return eachChannel(value, (part) => {
    const { [DATA_DB_FIELD]: _section, ...rest } = part;
    return rest;
  });
}

/**
 * Copy the database sections of the channels and `_data_db` of `current` to a newer version of the document that comes
 * without them: from the change stream (the configuration database does not store them), or read while the sensor
 * data database was unavailable.
 */
export function keepDataDb(theirs, current) {
  if (theirs._data_db?.available || !current?._data_db) {
    return theirs;
  }
  return copyDataDb({ ...theirs, _data_db: current._data_db }, current);
}

function fieldsetControl(desc, value, ctx) {
  const grid = h("div", { class: "form-grid" });
  const head = legend(fieldTitle(desc), fieldsetSub(desc), fieldTooltip(desc));
  const el = h("fieldset", { class: "fieldset config-group form-grid__wide" }, head, grid);
  // The database section of a channel is greyed out and left out of the document while the database is unavailable.
  // It is also left out while it is unchanged, so its row is kept as it is (its label may be empty): only an edited
  // section needs a label.
  const unavailable = () => desc.name === DATA_DB_FIELD && !ctx.dataDb.available;
  const control = {
    el,
    read: (errors, path) => {
      if (unavailable()) {
        return undefined;
      }
      if (initial !== null) {
        const found = [];
        const result = object.read(found, path);
        if (JSON.stringify(result) === initial) {
          return undefined;
        }
        errors.push(...found);
        if (!result.label.trim()) {
          errors.push({ path: [...path, "label"], message: "A label is required", control: object.locate(["label"]) });
        }
        return result;
      }
      return isSet() ? object.read(errors, path) : null;
    },
    locate: (loc) => object.locate(loc),
    invalid: (message) => markGroup(el, head, message),
    focus: () => el.querySelector(FOCUSABLE).focus(),
  };
  const object = objectFields(desc, value, grid, ctx, control);
  const isSet = nullToggle(desc, value, head, grid);
  // Compared with the section as loaded: the value of an edited section (see copyDataDb()) is not
  const loaded =
    value && Object.hasOwn(value, DATA_DB_LOADED)
      ? objectFields(desc, value[DATA_DB_LOADED], h("div"), ctx, control)
      : object;
  const initial = desc.name === DATA_DB_FIELD ? JSON.stringify(loaded.read([], [])) : null;
  if (desc.name === DATA_DB_FIELD) {
    // "Store data in database" comes first, left of the label (see config.css)
    el.classList.add("config-group--data-db");
    grid.prepend(object.locate(["enabled"]).el);
    let note = null;
    const update = () => {
      note?.remove();
      note = unavailable() ? dataDbNote(ctx.dataDb, ctx.settingsUrl) : null;
      el.disabled = Boolean(note);
      el.classList.toggle("config-group--unavailable", Boolean(note));
      if (note && ctx.dataDb.tooltip) {
        el.title = ctx.dataDb.tooltip;
      } else {
        el.removeAttribute("title");
      }
      if (note) {
        head.after(note);
      }
    };
    update();
    ctx.dataDbSections?.add({ el, update });
  }
  return control;
}

/** The first input below `el` that is not hidden (the select of a function call is hidden while it lists nothing). */
function firstVisible(el) {
  return [...el.querySelectorAll(FOCUSABLE)].find((input) => !input.closest("[hidden]"));
}

function toolButton(label, title, onClick) {
  return h(
    "button",
    {
      type: "button",
      class: "button button--small config-tool",
      title,
      aria: { label: title },
      on: { click: onClick },
    },
    label,
  );
}

/**
 * The first unused key of a keyed map or list: the first unused channel of the device type, if the channels are named,
 * else the first unused integer ("0", "1", ...).
 */
function nextKey(items, channels = []) {
  const used = new Set(items.map((item) => item.keyInput.value.trim()));
  const channel = channels.find((item) => !used.has(String(item.sid)));
  if (channel) {
    return String(channel.sid);
  }
  let key = 0;
  while (used.has(String(key))) {
    key += 1;
  }
  return String(key);
}

/** The note above the channels of a sensor whose channels may be named (see config/channels.js). */
function channelNote(type) {
  if (!type) {
    return "The channels are named while the device is online.";
  }
  return type.channels.length
    ? `The channels of the ${type.name}.`
    : `The device library lists no channels of the ${type.name}: enter the sids.`;
}

/** The note above the function calls of a sensor whose functions may be listed (see functionInput()). */
function functionNote(type) {
  if (!type) {
    return "The functions are listed while the device is online.";
  }
  return type.functions?.length
    ? `The functions of the ${type.name}.`
    : `The device library lists no functions of the ${type.name}: enter the names.`;
}

/**
 * The key of a map entry or of an item of a keyed list: a text input, or a select of the channels of the device type
 * if they are named (`named` and `ctx.channels`, see config/channels.js). The text input stays the value of the key:
 * the select writes to it, its "Other…" shows it to enter another sid. A sid the device type does not list stays
 * selectable.
 */
function keyField(labels, key, ctx, named) {
  const id = nextId();
  const input = h("input", { id, type: "text", class: "input input--mono", name: `${labels.name}.key` });
  input.value = key;
  const label = h("label", { class: "config-field__label", for: id }, `${labels.key} (key)`);
  const el = h("div", { class: "field config-field" }, label);
  const control = { el, invalid: (message) => markInput(input, el, message), focus: () => input.focus() };
  if (!named) {
    el.append(input);
    return { input, control };
  }
  const select = h("select", { id: nextId(), class: "input config-channel", name: `${labels.name}.channel` });
  const inputBox = h("span", { class: "config-node-field" }, input);
  // The names are long: the field spans two cells
  el.classList.add("config-span-2");
  el.append(select, inputBox);
  const target = () => (select.hidden || select.value === OTHER ? input : select);
  const sync = () => {
    inputBox.hidden = target() === select;
    label.htmlFor = target().id;
    select.title = select.selectedOptions[0].textContent;
  };
  /** Show the select while the channels are named, choosing the current key (or "Other…" while it is entered). */
  const refresh = (wasOther) => {
    const listed = ctx.channels?.channels ?? [];
    select.hidden = listed.length === 0;
    const current = input.value.trim();
    const sids = listed.map((channel) => String(channel.sid));
    // A sid the device type does not list stays selectable, unless it is being entered in "Other…"
    const extra = current !== "" && !sids.includes(current) && !wasOther ? [current] : [];
    select.replaceChildren(
      ...[...sids, ...extra].map((sid) => h("option", { value: sid }, channelLabel(sid, listed))),
      h("option", { value: OTHER }, "Other…"),
    );
    select.value = sids.includes(current) || extra.length ? current : OTHER;
    sync();
  };
  select.addEventListener("change", () => {
    if (select.value !== OTHER) {
      input.value = select.value;
    }
    sync();
  });
  refresh(false);
  control.invalid = (message) => markInput(target(), el, message);
  control.focus = () => target().focus();
  ctx.channelKeys.add({ el, refresh: () => refresh(!select.hidden && select.value === OTHER) });
  return { input, control };
}

/** An integer written with digits and an optional minus sign, e.g. the sid of a channel. */
const INTEGER_PATTERN = /^-?\d+$/;

/**
 * Lists and keyed maps: a fieldset of item boxes with buttons to add and remove items, and to reorder list items.
 * `entries` are [key, value] pairs (the key is null for lists), or null if the value is null. The items of a keyed
 * list (`keyName`, the integer field that tells them apart, e.g. the sid of a channel) are shown like the entries of
 * a keyed map, with that field as their key, and read as a list.
 */
function collectionControl(desc, entries, ctx, { labels, childDesc, keyed, keyName = null }) {
  const itemsEl = h("div", { class: "config-items" });
  const head = legend(labels.legend, labels.sub, fieldTooltip(desc));
  // The channels of a Tinkerforge device or LabNode are named by the type of the device, see config/channels.js
  const named = keyed && ctx.channelNames && desc.name === CHANNEL_LIST;
  // and the functions of its function calls on connect
  const calls = !keyed && ctx.channelNames && desc.name === FUNCTION_LIST && childDesc.widget === "fieldset";
  const note = named || calls ? h("p", { class: `field__hint config-${named ? "channel" : "function"}-note` }) : null;
  if (note) {
    const refresh = () => (note.textContent = (named ? channelNote : functionNote)(ctx.channels));
    ctx.typeNotes.add({ el: note, refresh });
    refresh();
  }
  const body = h("div", { class: "config-group__body" }, note, itemsEl);
  const el = h("fieldset", { class: "fieldset config-group form-grid__wide" }, head, body);
  const isSet = nullToggle(desc, entries, head, body);
  const items = [];

  const render = () => {
    itemsEl.replaceChildren(...items.map((item) => item.el));
    items.forEach((item, index) => {
      if (item.up) {
        item.up.disabled = index === 0;
        item.down.disabled = index === items.length - 1;
      }
    });
    itemsEl.hidden = items.length === 0;
  };
  const changed = () => {
    render();
    ctx.onChange();
  };
  const move = (item, delta) => {
    const index = items.indexOf(item);
    items.splice(index, 1);
    items.splice(index + delta, 0, item);
    changed();
  };
  const remove = (item) => {
    items.splice(items.indexOf(item), 1);
    changed();
  };

  const makeItem = (value, key) => {
    const grid = h("div", { class: "config-item__grid" });
    const tools = h("div", { class: "config-item__tools" });
    const item = { el: h("div", { class: "config-item" }, tools, grid) };
    const invalid = (message) => {
      item.el.classList.add("fieldset--invalid");
      grid.prepend(h("p", { class: "field__error config-group-error config-span-all" }, message));
    };
    item.control = { el: item.el, invalid, focus: () => firstVisible(item.el).focus() };
    if (keyed) {
      const field = keyField({ ...labels, name: desc.name }, key, ctx, named);
      item.keyInput = field.input;
      item.keyControl = field.control;
      item.control.focus = field.control.focus;
      grid.append(field.control.el);
    }
    if (childDesc.widget === "fieldset") {
      item.body = objectFields(childDesc, value, grid, ctx, item.control, calls);
    } else {
      item.body = buildControl(childDesc, value, ctx);
      grid.append(item.body.el);
    }
    if (!ctx.readOnly) {
      if (!keyed) {
        item.up = toolButton("↑", `Move ${labels.item} up`, () => move(item, -1));
        item.down = toolButton("↓", `Move ${labels.item} down`, () => move(item, 1));
        tools.append(item.up, item.down);
      }
      tools.append(toolButton("✕", `Remove ${labels.item}`, () => remove(item)));
    }
    return item;
  };

  for (const [key, value] of entries ?? []) {
    items.push(makeItem(value, key));
  }
  if (!ctx.readOnly) {
    const add = () => {
      const channels = named && ctx.channels ? ctx.channels.channels : [];
      const item = makeItem(initialValue(childDesc), keyed ? nextKey(items, channels) : null);
      items.push(item);
      changed();
      item.control.focus();
    };
    body.append(
      h(
        "button",
        { type: "button", class: "button button--small config-add", on: { click: add } },
        `+ Add ${labels.item}`,
      ),
    );
  }
  render();

  const control = {
    el,
    read(errors, path) {
      if (!isSet()) {
        return null;
      }
      if (!keyed) {
        return items.map((item, index) => item.body.read(errors, [...path, index]));
      }
      if (keyName) {
        const seen = new Set();
        return items.map((item, index) => {
          const key = item.keyInput.value.trim();
          const message = !INTEGER_PATTERN.test(key)
            ? `The ${keyName} must be an integer`
            : seen.has(Number(key))
              ? `Duplicate ${keyName}`
              : integerError(key);
          if (message) {
            errors.push({ path: [...path, index, keyName], message, control: item.keyControl });
          }
          seen.add(Number(key));
          return { [keyName]: message ? key : Number(key), ...item.body.read(errors, [...path, index]) };
        });
      }
      const out = {};
      for (const item of items) {
        const key = item.keyInput.value.trim();
        if (key === "" || Object.hasOwn(out, key)) {
          errors.push({
            path: [...path, key],
            message: key === "" ? "The key is required" : "Duplicate key",
            control: item.keyControl,
          });
        }
        out[key] = item.body.read(errors, [...path, key]);
      }
      return out;
    },
    locate(loc) {
      const [head2, ...rest] = loc;
      const index =
        keyed && !keyName
          ? items.findIndex((item) => item.keyInput.value.trim() === String(head2))
          : items.findIndex((item, i) => i === head2);
      if (index >= 0 && keyName && rest[0] === keyName) {
        return items[index].keyControl;
      }
      if (index >= 0) {
        return rest.length || childDesc.widget !== "fieldset" ? items[index].body.locate(rest) : items[index].control;
      }
      // Skip the tag of a union member, e.g. ["on_connect", "list[FunctionCall]", 0, "timeout"]
      return !keyed && typeof head2 === "string" && rest.length ? control.locate(rest) : control;
    },
    invalid: (message) => markGroup(el, head, message),
    focus: () => el.querySelector(`${FOCUSABLE}, button`).focus(),
  };
  return control;
}

function listControl(desc, value, ctx) {
  const entries = Array.isArray(value) ? value.map((item) => [null, item]) : value === null ? null : [];
  return collectionControl(desc, entries, ctx, { labels: listLabels(desc), childDesc: desc.items, keyed: false });
}

/** Whether a descriptor is a list of objects that are told apart by one of their fields (`key`, e.g. their sid). */
function isKeyedList(desc) {
  return Boolean(desc.key) && desc.items.widget === "fieldset" && desc.items.fields.some((f) => f.name === desc.key);
}

function keyedListControl(desc, value, ctx) {
  const keyOf = (item) => String((isPlainObject(item) ? item[desc.key] : null) ?? "");
  // The key is not part of the item, it has a field of its own
  const itemOf = (item) =>
    isPlainObject(item) ? Object.fromEntries(Object.entries(item).filter(([name]) => name !== desc.key)) : item;
  const entries = Array.isArray(value) ? value.map((item) => [keyOf(item), itemOf(item)]) : value === null ? null : [];
  const childDesc = { ...desc.items, fields: desc.items.fields.filter((field) => field.name !== desc.key) };
  return collectionControl(desc, entries, ctx, { labels: listLabels(desc), childDesc, keyed: true, keyName: desc.key });
}

function mapControl(desc, value, ctx) {
  const entries = value && typeof value === "object" ? Object.entries(value) : value === null ? null : [];
  return collectionControl(desc, entries, ctx, { labels: mapLabels(desc), childDesc: desc.values, keyed: true });
}

/**
 * Build the control of any descriptor. Widgets unknown to this version fall back to JSON editing. `parent` is the
 * fieldset descriptor of a field of an object, it selects the tooltip (see fieldTooltip()). `deviceFunction` marks the
 * function of a function call on the device (see functionInput()), `deviceArgs` its args (see argsInput()).
 */
export function buildControl(
  desc,
  value,
  ctx,
  { topLevel = false, parent = null, deviceFunction = false, deviceArgs = false } = {},
) {
  if (desc.widget === "fieldset") {
    return fieldsetControl(desc, value, ctx);
  }
  if (desc.widget === "list") {
    return isKeyedList(desc) ? keyedListControl(desc, value, ctx) : listControl(desc, value, ctx);
  }
  if (desc.widget === "keyed-map") {
    return mapControl(desc, value, ctx);
  }
  const known = SCALAR_WIDGETS.has(desc.widget) || desc.widget === "json";
  return scalarControl(
    known ? desc : { ...desc, widget: "json" },
    value,
    { topLevel, parent, deviceFunction, deviceArgs, id: nextId(), path: desc.name ?? "value" },
    ctx,
  );
}

/**
 * The order of the top level fields in the "General" fieldset: FIRST_FIELDS, a field that others depend on, then the
 * schema order, wide fields and checkboxes last.
 */
function generalRank(field) {
  const first = FIRST_FIELDS.indexOf(field.name);
  if (first >= 0) {
    return first - FIRST_FIELDS.length;
  }
  if (field.by_value) {
    return -0.5;
  }
  return field.widget === "checkbox" ? 2 : WIDE_FIELDS.has(field.name) ? 1 : 0;
}

/**
 * Build the form of a document.
 *
 * `collection` is an entry of `GET schema/`, `doc` the document (null for a new one, then the defaults are used) and
 * `options` the context {readOnly, references: {slug: [documents]}, nodeIds: [uuid], dataDb, settingsUrl, channelNames,
 * channels, onChange()}. `channelNames` tells that the channels (by the sid of each item of `channels`) are named by
 * the type of the device and the functions of `on_connect` are listed, `channels` is that type {name, channels:
 * [{sid, name}], functions: [{name, signature}]} while it is known (see config/channels.js).
 * `settingsUrl` is the admin settings page, null if the user is no admin. `dataDb` is the status of the sensor data
 * database (see DATA_DB_AVAILABLE): while it is unavailable, the database sections of the channels are greyed out and
 * left out of the value. `setDataDb(status)` changes it in place, keeping the values of the sections.
 *
 * Returns {el, read() -> {value, errors}, locate(loc) -> control or null, focus()}. Top level scalars are grouped in a
 * "General" fieldset; nested objects, lists and maps get a fieldset of their own. Keys of the document that are not
 * described by the schema are kept as they are.
 */
export function buildForm(collection, doc, options = {}) {
  const ctx = {
    readOnly: false,
    references: {},
    nodeIds: [],
    dataDb: DATA_DB_AVAILABLE,
    settingsUrl: null,
    devices: [],
    channelNames: false,
    channels: null,
    onChange: () => {},
    ...options,
    slug: collection.slug,
    unique: new Set(collection.unique_fields),
    uniqueAmong: collection.unique_among ?? "",
    dataDbSections: new Set(),
    nodeSelects: new Set(),
    deviceSelects: new Set(),
    channelKeys: new Set(),
    functionFields: new Set(),
    typeNotes: new Set(),
    onDevice: (device) => {
      chosenDevice = device;
      lockDeviceUid();
    },
  };
  let chosenDevice = null;
  let uidLocked = false;
  /**
   * The UID of a device chosen from the list of devices without a config is given by the device: it is filled in and
   * locked. It is unlocked again (keeping the value) for "Other…".
   */
  const lockDeviceUid = () => {
    const input = children.get("uid")?.el.querySelector("input");
    if (!input || (!chosenDevice && !uidLocked)) {
      return;
    }
    uidLocked = Boolean(chosenDevice);
    input.readOnly = uidLocked;
    input.classList.toggle("input--locked", uidLocked);
    if (chosenDevice) {
      input.value = String(chosenDevice.uid);
      input.title = "Given by the selected device";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    } else {
      input.removeAttribute("title");
    }
  };
  const fields = editableFields(collection.form);
  const value = doc ?? Object.fromEntries(fields.map((field) => [field.name, initialValue(field)]));
  const general = h("div", { class: "form-grid config-general" });
  const groups = h("div", { class: "config-groups" });
  const children = new Map();
  for (const field of fields) {
    const control = buildControl(
      field,
      Object.hasOwn(value, field.name) ? value[field.name] : initialValue(field),
      ctx,
      { topLevel: true },
    );
    children.set(field.name, control);
    if (isComposite(field)) {
      groups.append(control.el);
    }
  }
  /** Show, require or hide the fields that depend on the value of another one (`by_value`), e.g. a host address. */
  const syncDependent = () => {
    for (const { name, by_value: rules } of fields.filter((field) => field.by_value)) {
      const current = children.get(name).read([], [name]);
      const { required, unused } = Object.hasOwn(rules, current) ? rules[current] : { required: [], unused: [] };
      for (const other of new Set(Object.values(rules).flatMap((rule) => [...rule.required, ...rule.unused]))) {
        children.get(other).setUse({ required: required.includes(other), unused: unused.includes(other) });
      }
    }
  };
  syncDependent();
  lockDeviceUid(); // the uid may come after the device
  const scalars = fields.filter((field) => !isComposite(field)).sort((a, b) => generalRank(a) - generalRank(b));
  general.append(...scalars.map((field) => children.get(field.name).el));
  const generalSet = scalars.length
    ? h("fieldset", { class: "fieldset config-group" }, h("legend", {}, "General"), general)
    : null;
  const lock = h("fieldset", { class: "config-form__lock", disabled: ctx.readOnly }, generalSet, groups);
  const onChange = () => {
    syncDependent();
    ctx.onChange();
  };
  const el = h(
    "form",
    {
      class: "config-form",
      novalidate: true,
      on: { submit: (event) => event.preventDefault(), input: onChange, change: onChange },
    },
    lock,
  );
  const extras = unknownKeys(collection.form, value);
  return {
    el,
    /** The control of a top level field, or undefined. */
    control: (name) => children.get(name),
    /** Change the status of the sensor data database: lock or unlock the database sections, keeping their values. */
    setDataDb(status) {
      ctx.dataDb = status;
      for (const section of ctx.dataDbSections) {
        if (el.contains(section.el)) {
          section.update();
        } else {
          ctx.dataDbSections.delete(section); // replaced by a newer version of the document
        }
      }
    },
    /** Change the devices without a config to choose from (`devices`, see buildForm()), keeping the chosen one. */
    setDevices(devices) {
      ctx.devices = devices;
      for (const device of ctx.deviceSelects) {
        device.refresh();
      }
    },
    /**
     * Change the device type that names the channels and lists the functions (`channels`, see buildForm()), keeping
     * the keys, the functions and the other values. Does nothing if it did not change.
     */
    setChannels(channels) {
      if (channels === ctx.channels) {
        return;
      }
      ctx.channels = channels;
      for (const set of [ctx.channelKeys, ctx.functionFields, ctx.typeNotes]) {
        for (const entry of set) {
          if (el.contains(entry.el)) {
            entry.refresh();
          } else {
            set.delete(entry); // removed, or replaced by a newer version of the document
          }
        }
      }
    },
    /** Change the Kraken nodes to choose from (`nodeIds`, see buildForm()), keeping the chosen nodes. */
    setNodeIds(nodeIds) {
      ctx.nodeIds = nodeIds;
      for (const node of ctx.nodeSelects) {
        if (el.contains(node.el)) {
          node.refresh();
        } else {
          ctx.nodeSelects.delete(node); // replaced by a newer version of the document
        }
      }
    },
    /**
     * Replace the value of a top level field by rebuilding its control in place (other controls, and the focus in
     * them, are not touched). If the focus was in the replaced control, it moves to the same input of the new control,
     * with the same selection. Keys not described by the schema are replaced in the kept extras. Returns the new
     * control, or null for an extra key.
     */
    replace(name, fieldValue) {
      const old = children.get(name);
      if (!old) {
        if (fieldValue === undefined) {
          delete extras[name];
        } else {
          extras[name] = fieldValue;
        }
        ctx.onChange();
        return null;
      }
      const field = fields.find((item) => item.name === name);
      const control = buildControl(field, fieldValue === undefined ? initialValue(field) : fieldValue, ctx, {
        topLevel: true,
      });
      // The focused input is found again by its name (or label) and position among the inputs of that name.
      const active = old.el.ownerDocument.activeElement;
      const focused = old.el.contains(active) ? inputKey(active) : null;
      const index = focused === null ? -1 : namedInputs(old.el, focused).indexOf(active);
      const selection =
        index >= 0 && typeof active.selectionStart === "number" ? [active.selectionStart, active.selectionEnd] : null;
      old.el.replaceWith(control.el);
      children.set(name, control);
      const target = index >= 0 ? namedInputs(control.el, focused)[index] : null;
      if (target) {
        target.focus();
        if (selection) {
          target.setSelectionRange(...selection);
        }
      }
      onChange();
      return control;
    },
    read() {
      const errors = [];
      const out = { ...extras };
      for (const [name, control] of children) {
        const result = control.read(errors, [name]);
        if (result !== undefined) {
          out[name] = result;
        }
      }
      return { value: out, errors };
    },
    locate(loc) {
      const [head, ...rest] = loc;
      return children.has(head) ? children.get(head).locate(rest) : null;
    },
    focus: () => el.querySelector(FOCUSABLE)?.focus(),
  };
}

/** The name of an input, or its label if it has none (the "set" toggles, the UUID input of a node). */
function inputKey(input) {
  return input.getAttribute("name") ?? input.getAttribute("aria-label");
}

/** The inputs below `el` with the key `key` (inputs of the same name have the same widget). */
function namedInputs(el, key) {
  return [...el.querySelectorAll(FOCUSABLE)].filter((input) => inputKey(input) === key);
}

/** Remove all error marks of a form. */
export function clearMarks(el) {
  for (const node of el.querySelectorAll("[aria-invalid]")) {
    node.removeAttribute("aria-invalid");
  }
  for (const node of el.querySelectorAll(".field__error")) {
    node.remove();
  }
  for (const node of el.querySelectorAll(".fieldset--invalid")) {
    node.classList.remove("fieldset--invalid");
  }
}

/** Mark a control as invalid, and with it the enclosing list items and map entries (.fieldset--invalid). */
export function markControl(control, message) {
  control.invalid(message);
  for (let node = control.el; node; node = node.parentElement) {
    if (node.classList.contains("config-item")) {
      node.classList.add("fieldset--invalid");
    }
  }
}
