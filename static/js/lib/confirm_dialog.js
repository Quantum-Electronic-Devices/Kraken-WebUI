/**
 * A modal dialog that asks before a change that cannot be undone, centered over the page in the style of the password
 * dialog (lib/password_dialog.js), e.g. before a configuration is deleted (pages/config_edit.js). Optional checkboxes,
 * unchecked by default, offer more of the same, e.g. the sensors of a host to delete as well. An optional warning note
 * (always, or while a checkbox it is about is checked) and a button for an alternative to the change, e.g. disabling a
 * sensor instead of deleting it.
 */

import { alertBox, closeButton, closeModal, h, openModal } from "./dom.js";

/** The answer of the dialog when the button of the alternative was clicked. */
export const ALTERNATIVE = "alternative";

let dialogs = 0;

/**
 * Ask with a dialog appended to the body of `doc`. `groups` are [{text, options: [{value, label, quiet}]}]: a text and
 * a checkbox per option. `note` is a warning below the text, `checkedNote` one below the checkboxes that is only shown
 * while one of them is checked that is not `quiet`, `alternative` the label of a button between Cancel and the confirm
 * button. Resolves with the values of the checked options when confirmed, ALTERNATIVE when the alternative was chosen,
 * or null when cancelled (the Cancel button, the cross or Esc). The dialog is removed when it closes.
 */
export function confirmDialog({
  title,
  text,
  groups = [],
  note = null,
  checkedNote = null,
  alternative = null,
  confirmLabel = "Delete",
  doc = globalThis.document,
}) {
  dialogs += 1;
  const titleId = `confirm-dialog-title-${dialogs}`;
  const boxes = [];
  // The boxes the checkedNote is about
  const noted = [];
  const option = (list, { value, label, quiet = false }) => {
    const box = h("input", { type: "checkbox", value });
    boxes.push(box);
    if (!quiet) {
      noted.push(box);
    }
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
    const close = () => closeModal(el);
    const confirmButton = h("button", { type: "submit", class: "button button--danger" }, confirmLabel);
    const cancelButton = h("button", { type: "button", class: "button", on: { click: close } }, "Cancel");
    const choose = () => {
      result = ALTERNATIVE;
      close();
    };
    const alternativeButton = alternative
      ? h("button", { type: "button", class: "button confirm-dialog__alternative", on: { click: choose } }, alternative)
      : null;
    // Read out when it appears: it is about the option that was just checked
    const checkedNoteEl = checkedNote
      ? alertBox("warning", "warning", checkedNote, { role: "status", class: "confirm-dialog__note" })
      : null;
    const showCheckedNote = () => {
      if (checkedNoteEl) {
        checkedNoteEl.hidden = !noted.some((box) => box.checked);
      }
    };
    showCheckedNote();
    const el = h(
      "dialog",
      { class: "card card--accent confirm-dialog", aria: { labelledby: titleId } },
      h(
        "form",
        {
          class: "confirm-dialog__form",
          method: "dialog",
          on: {
            change: showCheckedNote,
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
        note ? alertBox("warning", "warning", note, { class: "confirm-dialog__note" }) : null,
        groups.map(groupEl),
        checkedNoteEl,
        h("div", { class: "confirm-dialog__actions" }, cancelButton, alternativeButton, confirmButton),
      ),
    );
    el.addEventListener("close", () => {
      el.remove();
      resolve(result);
    });
    doc.body.append(el);
    openModal(el);
    // Not the dangerous button: Enter right away cancels
    cancelButton.focus();
  });
}
