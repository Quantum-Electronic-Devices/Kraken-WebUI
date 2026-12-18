/**
 * The dialog that asks for the current password before a sensitive change, centered over the page (css/pages/admin.css):
 * a new email address on the profile page (pages/profile.js) and the demotion of the own account on the users page
 * (pages/admin_users.js).
 *
 * Confirm calls `onConfirm(password)`, which sends the change with the password. It returns `{passwordErrors: [...]}`
 * if the server refused the password: the errors are shown in the dialog, which stays open. Any other result closes
 * the dialog: the change was saved, or failed for another reason that the page shows itself. Confirm without a password
 * shows an error instead of sending. Cancel, the cross and Esc close the dialog without sending; `onClose()` is called
 * whenever it closes, and nothing of the password is kept.
 */

import { h, icon } from "./dom.js";

/** The title of the dialog. */
export const PASSWORD_TITLE = "Password required";
/** The text of the dialog, kept generic: it asks for the password before any sensitive change. */
export const PASSWORD_TEXT = "Password required to change sensitive data.";
/** The error of the dialog if Confirm is pressed without a password, shown like a wrong one. */
export const PASSWORD_EMPTY = "Enter your password.";

/**
 * Create the dialog and append it to the body of `doc`, closed. Returns {el, input, error, confirmButton, cancelButton,
 * confirming, open(), close(), confirm(event)}: `confirming` is true while `onConfirm` runs, `confirm(event)` returns
 * the result of `onConfirm` once the dialog closed, or null while it stays open.
 */
export function passwordDialog({ onConfirm, onClose = () => {}, doc = globalThis.document }) {
  const passwordInput = h("input", {
    class: "input",
    id: "password-dialog-input",
    type: "password",
    autocomplete: "current-password",
  });
  const error = h("span", { class: "field__error", role: "alert" });
  error.hidden = true;
  const confirmButton = h(
    "button",
    { type: "submit", class: "button button--primary" },
    h("span", { class: "spinner", aria: { hidden: "true" } }),
    "Confirm",
  );
  const cancelButton = h("button", { type: "button", class: "button", on: { click: () => close() } }, "Cancel");
  /** The cross in the upper right corner, like the one of the topology's detail panel: closes like Cancel. */
  const closeButton = h(
    "button",
    {
      type: "button",
      class: "password-dialog__close",
      title: "Close",
      aria: { label: "Close" },
      on: { click: () => close() },
    },
    icon("close"),
  );
  const el = h(
    "dialog",
    { class: "card card--accent password-dialog", aria: { labelledby: "password-dialog-title" } },
    h(
      "form",
      { class: "password-dialog__form", method: "dialog", on: { submit: (event) => confirm(event) } },
      closeButton,
      h("h2", { id: "password-dialog-title" }, PASSWORD_TITLE),
      h("p", { class: "password-dialog__text" }, PASSWORD_TEXT),
      h(
        "div",
        { class: "field" },
        h("label", { class: "admin-field__label", for: "password-dialog-input" }, "Password"),
        passwordInput,
        error,
      ),
      h("div", { class: "password-dialog__actions" }, cancelButton, confirmButton),
    ),
  );
  doc.body.append(el);
  const dialog = { el, input: passwordInput, error, confirmButton, cancelButton, confirming: false };
  /** Busy while the change is sent: the button is blue with the spinning circle, like "Sign in". */
  const busy = (on) => {
    confirmButton.disabled = on;
    cancelButton.disabled = on;
    confirmButton.classList.toggle("button--busy", on);
    if (on) {
      confirmButton.setAttribute("aria-busy", "true");
    } else {
      confirmButton.removeAttribute("aria-busy");
    }
  };
  const showError = (messages) => {
    error.textContent = messages ? messages.join(" ") : "";
    error.hidden = !messages;
    if (messages) {
      passwordInput.setAttribute("aria-invalid", "true");
    } else {
      passwordInput.removeAttribute("aria-invalid");
    }
  };
  function open() {
    passwordInput.value = "";
    showError(null);
    if (typeof el.showModal === "function") {
      el.showModal();
    } else {
      el.setAttribute("open", "");
    }
    passwordInput.focus();
  }
  function close() {
    if (typeof el.close === "function") {
      el.close();
    } else {
      el.removeAttribute("open");
      el.dispatchEvent(new Event("close"));
    }
  }
  async function confirm(event) {
    event.preventDefault(); // Not the browser's own closing of a method="dialog" form
    if (dialog.confirming) {
      return null;
    }
    if (!passwordInput.value) {
      // Not the browser's balloon of a required field: the same error line as a wrong password
      showError([PASSWORD_EMPTY]);
      passwordInput.focus();
      return null;
    }
    dialog.confirming = true;
    busy(true);
    let result;
    try {
      result = await onConfirm(passwordInput.value);
    } finally {
      busy(false);
      dialog.confirming = false;
    }
    if (result?.passwordErrors) {
      showError(result.passwordErrors);
      passwordInput.select();
      return null;
    }
    close();
    return result;
  }
  // Closed by Cancel, the cross, Esc or after the change: nothing of the password is kept
  el.addEventListener("close", () => {
    passwordInput.value = "";
    showError(null);
    onClose();
  });
  return Object.assign(dialog, { open, close, confirm });
}
