/** The panel "JSON" of the editor (pages/config_edit.js): a preview of the document, or its raw JSON to edit. */

import { copyText } from "../lib/clipboard.js";
import { h } from "../lib/dom.js";
import { withoutDataDb } from "./data_db.js";
import { jsonIntegerError } from "./integers.js";

/** The JSON of a document as the configuration database stores it: without the database sections of the channels. */
const documentJson = (value) => JSON.stringify(withoutDataDb(value), null, 2);

export class JsonPanel {
  /** `onToggle()` is called by the button "Edit raw" / "Back to form", which is only shown if `canEdit`. */
  constructor({ canEdit, doc, clipboard, setTimeoutFn, clearTimeoutFn, onToggle }) {
    this.deps = { doc, clipboard, setTimeoutFn, clearTimeoutFn };
    this.raw = false; // whether the raw JSON is edited
    this.copyReset = null;
    this.preview = h("pre", { class: "config-json__preview" });
    this.rawInput = h("textarea", {
      class: "input input--mono config-json__raw",
      rows: 18,
      spellcheck: "false",
      aria: { label: "Raw JSON of the document" },
      hidden: true,
    });
    this.rawError = h("span", { class: "field__error", hidden: true });
    this.rawToggle = h(
      "button",
      {
        type: "button",
        class: "button button--small config-json__toggle",
        aria: { pressed: "false" },
        on: { click: onToggle },
      },
      "Edit raw",
    );
    this.copyButton = h(
      "button",
      {
        type: "button",
        class: "button button--small config-json__copy",
        aria: { live: "polite" },
        on: { click: () => this.copy() },
      },
      "Copy",
    );
    this.el = h(
      "section",
      { class: "config-json", aria: { label: "JSON" } },
      h(
        "div",
        { class: "config-json__head" },
        h("h2", {}, "JSON"),
        h("div", { class: "config-json__tools" }, this.copyButton, canEdit ? this.rawToggle : null),
      ),
      this.preview,
      this.rawInput,
      this.rawError,
    );
  }

  /** Show a document in the preview. */
  show(value) {
    this.preview.textContent = documentJson(value);
  }

  /** Fill the raw JSON with a document. */
  fill(value) {
    this.rawInput.value = documentJson(value);
  }

  /** The document of the raw JSON, or null if it cannot be parsed, which is shown below it. */
  parse() {
    try {
      const value = JSON.parse(this.rawInput.value);
      if (!value || typeof value !== "object" || Array.isArray(value)) {
        throw new Error("The document must be a JSON object");
      }
      const error = jsonIntegerError(this.rawInput.value);
      if (error) {
        throw new Error(error);
      }
      return value;
    } catch (error) {
      this.rawError.hidden = false;
      this.rawError.textContent = `Invalid JSON: ${error.message}`;
      return null;
    }
  }

  /** Show the raw JSON to edit it, or the preview. */
  setRaw(raw) {
    this.raw = raw;
    this.rawError.hidden = true;
    this.rawInput.hidden = !raw;
    this.preview.hidden = raw;
    this.rawToggle.setAttribute("aria-pressed", String(raw));
    this.rawToggle.textContent = raw ? "Back to form" : "Edit raw";
  }

  /** Whether the raw JSON is edited and differs from the document `base`. */
  differs(base) {
    return this.raw && this.rawInput.value !== documentJson(base);
  }

  /** Copy the JSON as shown: the raw text while editing it, else the preview. Returns true on success. */
  async copy() {
    const { doc, clipboard, setTimeoutFn, clearTimeoutFn } = this.deps;
    const copied = await copyText(this.raw ? this.rawInput.value : this.preview.textContent, { clipboard, doc });
    this.copyButton.textContent = copied ? "Copied" : "Copy failed";
    clearTimeoutFn(this.copyReset);
    this.copyReset = setTimeoutFn(() => {
      this.copyButton.textContent = "Copy";
    }, 1500);
    return copied;
  }
}
