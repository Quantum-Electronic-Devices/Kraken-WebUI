import { h, icon } from "./dom.js";

/**
 * Copy text to the clipboard.
 *
 * The asynchronous Clipboard API only exists in secure contexts (HTTPS or localhost). The web interface is often
 * served via plain HTTP in a lab network, so the legacy `document.execCommand("copy")` on a temporary, visually hidden
 * text area is used as a fallback.
 */

/**
 * Copy `text` to the clipboard. Resolves to true on success, false if the browser refused.
 *
 * `clipboard` is `navigator.clipboard` (undefined in insecure contexts), `doc` the document for the fallback.
 */
export async function copyText(text, { clipboard = globalThis.navigator?.clipboard, doc = globalThis.document } = {}) {
  if (clipboard?.writeText) {
    try {
      await clipboard.writeText(text);
      return true;
    } catch {
      // Denied (e.g. no permission): try the fallback
    }
  }
  const active = doc.activeElement;
  const area = doc.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.className = "visually-hidden";
  doc.body.append(area);
  area.select();
  let copied = false;
  try {
    copied = Boolean(doc.execCommand?.("copy"));
  } catch {
    copied = false;
  }
  area.remove();
  active?.focus?.();
  return copied;
}

/** How long a copy button shows whether copying worked, in ms. */
export const COPY_FEEDBACK_MS = 1500;

/**
 * A small icon button that copies `text` to the clipboard. It briefly shows a check mark, or a cross if the browser
 * refused, then the copy icon again. `label` is its tooltip and accessible name. `text` may be a function that returns
 * the text when the button is clicked, e.g. the value of an input.
 */
export function copyButton(
  text,
  {
    label = "Copy",
    clipboard,
    doc,
    setTimeoutFn = globalThis.setTimeout,
    clearTimeoutFn = globalThis.clearTimeout,
  } = {},
) {
  let reset = null;
  const show = (name, title, failed = false) => {
    button.replaceChildren(icon(name));
    button.title = title;
    button.setAttribute("aria-label", title);
    button.classList.toggle("copy-button--failed", failed);
  };
  const copy = async () => {
    const copied = await copyText(typeof text === "function" ? text() : text, { clipboard, doc });
    show(copied ? "check" : "cross", copied ? "Copied" : "Copy failed", !copied);
    clearTimeoutFn(reset);
    reset = setTimeoutFn(() => show("copy", label), COPY_FEEDBACK_MS);
  };
  const button = h(
    "button",
    { type: "button", class: "copy-button", title: label, aria: { label }, on: { click: copy } },
    icon("copy"),
  );
  return button;
}
