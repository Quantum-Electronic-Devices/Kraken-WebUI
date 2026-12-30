/** Solves the puzzles of the sign-in with a Web Worker (login/solver.js) per processor core. */

import { makeChallenge } from "./puzzle.js";

/** How long a worker hashes before it answers, in ms: the longest time until it takes up another puzzle. */
export const SLICE = 100;
/** How long the hash rate is measured in ms. */
export const MEASURE = 200;

/** Sends tasks to a worker and matches its answers. */
class Client {
  constructor(worker) {
    this.worker = worker;
    this.waiting = new Map(); // id -> the resolvers of the promise
    this.count = 0;
    worker.onmessage = ({ data: { id, ...answer } }) => {
      this.waiting.get(id).resolve(answer);
      this.waiting.delete(id);
    };
    worker.onerror = () => this.waiting.forEach(({ reject }) => reject(new Error("The solver failed.")));
  }

  ask(task) {
    const id = (this.count += 1);
    return new Promise((resolve, reject) => {
      this.waiting.set(id, { resolve, reject });
      this.worker.postMessage({ id, ...task });
    });
  }
}

export class SolverPool {
  /** `module` is the compiled hashwx.wasm. */
  constructor(solverUrl, module, { WorkerClass = globalThis.Worker, cores = navigator.hardwareConcurrency } = {}) {
    this.workers = Array.from({ length: cores }, () => {
      const worker = new WorkerClass(solverUrl, { type: "module" });
      worker.postMessage({ module });
      return new Client(worker);
    });
    this.rate = null;
  }

  /** Load hashwx.wasm and start the workers. Rejects if the browser has no WebAssembly. */
  static async create(solverUrl, moduleUrl, { fetchFn = globalThis.fetch, ...options } = {}) {
    const response = await fetchFn(moduleUrl);
    return new SolverPool(solverUrl, await WebAssembly.compile(await response.arrayBuffer()), options);
  }

  /**
   * Find the counter for the puzzle {seed, username, nonce, effort, perFunction}. Resolves to it, or to null if it was
   * not found within `budget` ms or before `signal` was aborted. `onProgress` gets the number of hashes tried.
   */
  async solve({ seed, username, nonce, effort, perFunction }, { budget, signal, onProgress = () => {} }) {
    const challenge = await makeChallenge(seed, username, nonce);
    const start = performance.now();
    let solution = null;
    let tried = 0;
    const isDone = () => solution !== null || Boolean(signal?.aborted) || performance.now() - start >= budget;
    // Every worker takes every n-th function, so that none is used twice
    const work = async (worker, index) => {
      let next = index * perFunction;
      while (!isDone()) {
        const answer = await worker.ask({ challenge, effort, counter: next, perFunction, time: SLICE });
        tried += answer.tried;
        next = answer.counter;
        if (answer.isSolved) {
          solution ??= answer.counter;
        } else if (next % perFunction === 0) {
          next += (this.workers.length - 1) * perFunction;
        }
        if (!isDone()) {
          onProgress(tried);
        }
      }
    };
    await Promise.race(this.workers.map(work));
    const time = performance.now() - start;
    if (time >= MEASURE) {
      this.rate = (1000 * tried) / time;
    }
    return solution;
  }

  /** The hashes per second of all workers: measured on first use, then taken from the last puzzle. */
  async measure(perFunction) {
    if (this.rate === null) {
      const unsolvable = { seed: "", username: "", nonce: "", effort: 2 ** 63, perFunction };
      await this.solve(unsolvable, { budget: 1 }); // Until the workers have started
      await this.solve(unsolvable, { budget: MEASURE });
    }
    return this.rate;
  }

  close() {
    this.workers.forEach(({ worker }) => worker.terminate());
  }
}
