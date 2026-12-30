/**
 * Login page: sign in through the queue of the server (login/client.js). Until the answer is there, the "Sign in"
 * button is disabled and shows a spinning circle (a static one with reduced motion, see kraken.css). While the browser
 * solves a puzzle to be served earlier, the page shows why it takes longer and how far it is.
 *
 * If anything unexpected happens (an expired page, a server error), the browser sends the form itself
 * and shows the answer of the server, as it does without this script.
 */

import { errorAlert, h } from "../lib/dom.js";
import { signIn } from "../login/client.js";
import { SolverPool } from "../login/solver_pool.js";

export const BUSY = "button--busy";

/** The box with the progress of a puzzle: update({effort, tried, rate}), or null to hide it. */
function progressBox() {
  const bar = h("progress", { class: "login__progress", max: "1", aria: { label: "Progress" } });
  const text = h("span");
  const box = h(
    "div",
    { class: "login__puzzle", hidden: true },
    h("p", { class: "login__text", role: "status" }, "Many sign-in attempts at the moment. ", text),
    bar,
  );
  const update = (progress) => {
    box.hidden = progress === null;
    if (progress) {
      const { effort, tried, rate } = progress;
      const seconds = Math.ceil(effort / rate);
      text.textContent = `Your browser solves a puzzle to be served first, which takes about ${seconds} s.`;
      // The chance that it is solved by now: nobody knows how many hashes are left
      bar.value = 1 - Math.exp(-tried / effort);
    }
  };
  return { box, update };
}

/** Sign in when `form` is submitted. `run`, `createSolver` and `open` (load a page) are replaced by the tests. */
export function mount(
  form,
  {
    win = form.ownerDocument.defaultView,
    run = signIn,
    createSolver = () => SolverPool.create(form.dataset.solverUrl, form.dataset.moduleUrl),
    open = (url) => win.location.assign(url),
  } = {},
) {
  const button = form.querySelector("button[type=submit]");
  const password = form.querySelector("[name=password]");
  const { box, update } = progressBox();
  button.before(box);

  const setBusy = (isBusy) => {
    button.disabled = isBusy;
    button.classList.toggle(BUSY, isBusy);
    if (isBusy) {
      button.setAttribute("aria-busy", "true");
    } else {
      button.removeAttribute("aria-busy");
    }
  };
  const submit = async () => {
    const fields = new win.FormData(form);
    setBusy(true);
    form.querySelector(".alert")?.remove(); // The error of the last attempt
    try {
      const options = { url: form.action, paramsUrl: form.dataset.paramsUrl, createSolver, onProgress: update };
      const { redirect, error } = await run(fields, options);
      if (redirect) {
        open(redirect);
        return; // The button stays busy until the page is loaded
      }
      form.prepend(errorAlert(error));
    } catch {
      form.submit();
      return;
    } finally {
      update(null);
    }
    setBusy(false);
    password.value = "";
    password.focus();
  };
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  // A page restored from the back/forward cache gets its button back
  win.addEventListener("pageshow", (event) => {
    if (event.persisted) {
      setBusy(false);
    }
  });
  return { button, submit };
}

export function autoMount(doc = globalThis.document) {
  const form = doc?.querySelector("form.login__card");
  return form ? mount(form) : null;
}

autoMount();
