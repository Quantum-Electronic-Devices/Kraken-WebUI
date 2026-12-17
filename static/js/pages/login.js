/**
 * Login page: show that a sign-in is on its way. The server lets each client address and username try once per second
 * and makes a faster attempt wait (see web.views.login), so the answer can take up to a second: on submit the "Sign
 * in" button is disabled and shows a spinning circle (a static one with reduced motion, see kraken.css) until the page
 * answers. A page restored from the back/forward cache gets its button back.
 */

export const BUSY = "button--busy";

/** Mark the button of `form` as busy on submit, and ready again when the page is shown from the cache. */
export function mount(form, win = form.ownerDocument.defaultView) {
  const button = form.querySelector("button[type=submit]");
  const ready = () => {
    button.disabled = false;
    button.classList.remove(BUSY);
    button.removeAttribute("aria-busy");
  };
  form.addEventListener("submit", () => {
    // After the submission started: a disabled submitter would not be sent with the form
    button.disabled = true;
    button.classList.add(BUSY);
    button.setAttribute("aria-busy", "true");
  });
  win.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      ready();
    }
  });
  return { button, ready };
}

export function autoMount(doc = globalThis.document) {
  const form = doc?.querySelector("form.login__card");
  return form ? mount(form) : null;
}

autoMount();
