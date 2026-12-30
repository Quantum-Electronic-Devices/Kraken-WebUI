/**
 * Signing in through the queue of the server (core/login_queue.py), where the attempt that proves the most work goes
 * first. The browser starts with the effort the server suggests, usually none. If the server is too busy to check the
 * password, the proof is not used up: the browser sends it again now and then, while it solves a puzzle of twice the
 * effort. It gives up when the puzzles would take longer than the budget.
 */

import { normalizeUsername, toHex } from "./puzzle.js";

const NONCE_SIZE = 16;
const HEADERS = { Accept: "application/json" };
const NO_PROOF = { effort: 0 };

/**
 * The next bid after the effort `last`: the suggested one, but at least twice the last one. Null if that takes more
 * than the `affordable` hashes, i.e. the browser gives up. A suggestion alone is no reason to give up, and it gets a
 * quarter of the budget at most: it describes the past minute, and someone could have driven it up.
 */
export function nextEffort(last, { suggested, smallest, affordable }) {
  let effort = suggested;
  while (effort > smallest && effort > affordable / 4) {
    effort /= 2;
  }
  effort = Math.max(effort, smallest, 2 * last);
  return effort <= affordable ? effort : null;
}

/** A time around `ms`, so that the browsers that were refused together do not come back together. */
const jitter = (ms) => ms * (0.75 + Math.random() / 2);

/**
 * Send the sign-in `fields` (a FormData) to `url`. Resolves to {redirect}, the page to open, or {error}. Rejects if the
 * server or the solver does not answer as expected.
 *
 * `createSolver` resolves to a SolverPool, once the first puzzle comes up. `onProgress` gets {effort, tried, rate}
 * while a puzzle is solved and null while the attempt waits for the server.
 */
export async function signIn(
  fields,
  { url, paramsUrl, createSolver, onProgress, fetchFn = globalThis.fetch, wait = globalThis.setTimeout },
) {
  const username = normalizeUsername(fields.get("username"));
  let solver = null;
  let spent = 0; // The time spent on puzzles in ms

  const send = async (proof, signal) => {
    const body = new FormData();
    for (const [name, value] of [...fields, ...Object.entries(proof)]) {
      body.append(name, value);
    }
    const response = await fetchFn(url, { method: "POST", headers: HEADERS, body, signal });
    return { status: response.status, data: await response.json() };
  };

  /** Send a refused attempt again until it is served. Its answer is the final one. */
  const resend = async (proof, pause, signal) => {
    for (;;) {
      await new Promise((resolve) => wait(resolve, jitter(pause)));
      const { status, data } = signal.aborted ? { status: 400 } : await send(proof, signal);
      if (status === 400) {
        return new Promise(() => {}); // The proof has expired: leave it to the next one
      }
      if (status !== 503) {
        return { answer: data };
      }
    }
  };

  /** The effort of the next attempt after the `refused` one, null to give up. */
  const chooseEffort = async (refused, params, budget) => {
    const suggested = Math.max(params.suggested_effort, refused?.suggested ?? 0);
    const giveUp = refused ? null : 0; // The first attempt is always sent
    if (!refused && suggested === 0) {
      return 0;
    }
    let rate;
    try {
      solver ??= await createSolver();
      rate = await solver.measure(params.nonces_per_function);
    } catch {
      return giveUp; // No WebAssembly, or no crypto.subtle on a page without HTTPS: only attempts without a proof
    }
    const limits = { suggested, smallest: params.smallest_effort, affordable: (rate * budget) / 1000 };
    return nextEffort(refused?.proof.effort ?? 0, limits) ?? giveUp;
  };

  const solve = async (effort, params, budget, signal) => {
    if (effort === 0) {
      return { proof: NO_PROOF };
    }
    const { seed, nonces_per_function: perFunction } = params;
    const nonce = toHex(crypto.getRandomValues(new Uint8Array(NONCE_SIZE)));
    const { rate } = solver;
    const report = (tried) => onProgress({ effort, tried, rate });
    report(0);
    const puzzle = { seed, username, nonce, effort, perFunction };
    const counter = await solver.solve(puzzle, { budget, signal, onProgress: report });
    return { proof: counter === null ? null : { effort, seed, nonce, counter } };
  };

  let refused = null; // The last attempt the server was too busy for: {proof, error, suggested}
  let isRepeated = false; // Whether the last proof was not accepted
  try {
    for (;;) {
      const params = await (await fetchFn(paramsUrl, { headers: HEADERS })).json();
      const budget = 1000 * params.solving_budget - spent;
      const effort = await chooseEffort(refused, params, budget);
      if (effort === null) {
        return { error: refused.error };
      }
      const controller = new AbortController();
      const { signal } = controller;
      const start = performance.now();
      const candidates = [solve(effort, params, budget, signal)];
      if (refused) {
        candidates.push(resend(refused.proof, 1000 * params.resend_pause, signal));
      }
      let first;
      try {
        first = await Promise.race(candidates);
      } finally {
        controller.abort(); // A proof of more work replaces the refused one, and an answer ends the solving
      }
      spent += performance.now() - start;
      if (first.answer) {
        return first.answer;
      }
      // The puzzle took too long: without any attempt so far, try it without a proof
      const proof = first.proof ?? (refused ? null : NO_PROOF);
      if (proof === null) {
        return { error: refused.error };
      }
      onProgress(null);
      const { status, data } = await send(proof);
      if (status === 503) {
        refused = { proof, error: data.error, suggested: data.suggested_effort };
        isRepeated = false;
      } else if (status === 400 && !isRepeated) {
        isRepeated = true; // The seed has expired meanwhile: the same effort again, with a new one
      } else {
        return data;
      }
    }
  } finally {
    solver?.close();
  }
}
