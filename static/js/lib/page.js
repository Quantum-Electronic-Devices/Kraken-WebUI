/** Helpers for the life cycle of a page. */

/**
 * Call `callback` when the browser shows the page again from its back/forward cache, e.g. after the back button.
 * The page then shows the state it had when it was left, without loading anything, so its data must be loaded again.
 */
export function onPageRestore(callback, win = globalThis.window) {
  win.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      callback();
    }
  });
}
