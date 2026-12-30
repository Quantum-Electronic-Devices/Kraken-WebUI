/**
 * The Web Worker that solves the puzzles of the sign-in, one per processor core. It is started by login/solver_pool.js.
 * The first message to it is {module}, the compiled hashwx.wasm. The others are
 * {id, challenge, effort, counter, perFunction, time}: try the counters from `counter` on, for `time` ms at most and
 * not beyond the ones that share its function. The answer is {id, isSolved, counter, tried}, with the solution or the
 * next counter to try.
 */

import { HashWX } from "./hashwx.js";
import { functionSeed } from "./puzzle.js";

/** The hashes between two looks at the clock: less than a ms. */
export const CHUNK = 64;

/** Answer the messages sent to the worker `scope`. */
export function listen(scope, now = () => performance.now()) {
  let hashwx = null;
  let current = ""; // The seed of the function in use
  scope.addEventListener("message", async ({ data }) => {
    if (data.module) {
      hashwx = new HashWX(data.module);
      return;
    }
    const { id, challenge, effort, perFunction, time } = data;
    const seed = await functionSeed(challenge, Math.floor(data.counter / perFunction));
    // Nothing is awaited from here on, so another message cannot replace the function meanwhile
    if (current !== seed.join()) {
      hashwx.make(seed);
      current = seed.join();
    }
    const limit = 2n ** 64n / BigInt(effort);
    const end = (Math.floor(data.counter / perFunction) + 1) * perFunction;
    const start = now();
    let { counter } = data;
    let isSolved = false;
    while (!isSolved && counter < end && now() - start < time) {
      for (const stop = Math.min(counter + CHUNK, end); !isSolved && counter < stop; counter += 1) {
        isSolved = hashwx.hash(BigInt(counter)) < limit;
      }
    }
    scope.postMessage({ id, isSolved, counter: isSolved ? counter - 1 : counter, tried: counter - data.counter });
  });
}

/** Listen if `scope` is that of a worker; the unit tests import the module in a page. */
export function autoListen(scope = globalThis) {
  if (scope.WorkerGlobalScope) {
    listen(scope);
  }
}

autoListen();
