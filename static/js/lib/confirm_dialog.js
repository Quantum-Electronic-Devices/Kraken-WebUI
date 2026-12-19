/**
 * A modal dialog that asks before a change that cannot be undone, centered over the page in the style of the password
 * dialog (lib/password_dialog.js), e.g. before a configuration is deleted (pages/config_edit.js). Optional checkboxes,
 * unchecked by default, offer more of the same, e.g. the sensors of a host to delete as well.
 */

import { closeButton, h } from "./dom.js";

let dialogs = 0;

/**
 * Ask with a dialog appended to the body of `doc`. `groups` are [{text, options: [{value, label}]}]: a text and
 * a checkbox per option. Resolves with the values of the checked options when confirmed, or null when cancelled (the
 * Cancel button, the cross or Esc). The dialog is removed when it closes.
 */
export function confirmDialog({ title, text, groups = [], confirmLabel = "Delete", doc = globalThis.document }) {
  dialogs += 1;
  const titleId = `confirm-dialog-title-${dialogs}`;
  const boxes = [];
  const option = (list, { value, label }) => {
    const box = h("input", { type: "checkbox", value });
    boxes.push(box);
    list.push(box);
    return h("label", { class: "confirm-dialog__option" }, box, h("span", { class: "confirm-dialog__label" }, label));
  };
  /** A group of options: its text, a "Select all" box if it has more than one, and the options in a scrolling list. */
  const groupEl = (group) => {
    const list = [];
    const options = group.options.map((item) => option(list, item));
    const all = h("input", { type: "checkbox", class: "confirm-dialog__all" });
    const sync = () => {
      const checked = list.filter((box) => box.checked).length;
      all.checked = checked === list.length;
      all.indeterminate = checked > 0 && checked < list.length;
    };
    all.addEventListener("change", () => {
      for (const box of list) {
        box.checked = all.checked;
      }
    });
    for (const box of list) {
      box.addEventListener("change", sync);
    }
    return h(
      "div",
      { class: "confirm-dialog__group", role: "group", aria: { label: group.text } },
      h("p", { class: "confirm-dialog__text" }, group.text),
      list.length > 1
        ? h("label", { class: "confirm-dialog__option confirm-dialog__option--all" }, all, h("span", {}, "Select all"))
        : null,
      h("div", { class: "confirm-dialog__options" }, options),
    );
  };
  return new Promise((resolve) => {
    let result = null;
    const close = () => (typeof el.close === "function" ? el.close() : el.dispatchEvent(new Event("close")));
    const confirmButton = h("button", { type: "submit", class: "button button--danger" }, confirmLabel);
    const cancelButton = h("button", { type: "button", class: "button", on: { click: close } }, "Cancel");
    const el = h(
      "dialog",
      { class: "card card--accent confirm-dialog", aria: { labelledby: titleId } },
      h(
        "form",
        {
          class: "confirm-dialog__form",
          method: "dialog",
          on: {
            submit: (event) => {
              event.preventDefault();
              result = boxes.filter((box) => box.checked).map((box) => box.value);
              close();
            },
          },
        },
        closeButton("Close", close),
        h("h2", { id: titleId }, title),
        h("p", { class: "confirm-dialog__text" }, text),
        groups.map(groupEl),
        h("div", { class: "confirm-dialog__actions" }, cancelButton, confirmButton),
      ),
    );
    el.addEventListener("close", () => {
      el.remove();
      resolve(result);
    });
    doc.body.append(el);
    if (typeof el.showModal === "function") {
      el.showModal();
    } else {
      el.setAttribute("open", "");
    }
    // Not the dangerous button: Enter right away cancels
    cancelButton.focus();
  });
}
