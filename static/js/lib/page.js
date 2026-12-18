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

/**
 * Point the browser's search shortcut Ctrl+F (Cmd+F on macOS) to the search field `input` of the page: the first press
 * moves the focus to the field and selects its text. Pressed again while the field has the focus, the browser's own
 * search opens as usual, as it does while the field cannot take the focus (e.g. hidden). Returns a function that
 * removes the shortcut.
 */
export function findInSearchField(input, doc = input.ownerDocument) {
  const onKeydown = (event) => {
    const find =
      (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f";
    if (!find || doc.activeElement === input) {
      return;
    }
    input.focus();
    if (doc.activeElement === input) {
      event.preventDefault();
      input.select();
    }
  };
  doc.addEventListener("keydown", onKeydown);
  return () => doc.removeEventListener("keydown", onKeydown);
}

/** Ask before leaving the page while `hasChanges()` is true. Returns the handler (for tests). */
export function guardUnload(win, hasChanges) {
  const handler = (event) => {
    if (hasChanges()) {
      event.preventDefault();
      event.returnValue = "";
    }
  };
  win?.addEventListener("beforeunload", handler);
  return handler;
}
