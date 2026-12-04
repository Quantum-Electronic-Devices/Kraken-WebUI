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
