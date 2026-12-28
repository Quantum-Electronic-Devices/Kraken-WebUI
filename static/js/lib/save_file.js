/** Save data of a page as a file. */

import { h } from "./dom.js";

/** The browser may start the download only after the click was handled: the URL stays valid for this time (ms). */
const REVOKE_DELAY = 1000;

/** Save `blob` as the file `filename` with a temporary link. */
export function saveBlob(
  blob,
  filename,
  { doc = globalThis.document, urlApi = globalThis.URL, setTimeoutFn = globalThis.setTimeout } = {},
) {
  const href = urlApi.createObjectURL(blob);
  const link = h("a", { href, download: filename, hidden: true });
  doc.body.append(link);
  link.click();
  link.remove();
  setTimeoutFn(() => urlApi.revokeObjectURL(href), REVOKE_DELAY);
}
