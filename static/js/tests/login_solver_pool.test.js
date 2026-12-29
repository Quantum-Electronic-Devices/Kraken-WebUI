import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

import { HashWX } from "../login/hashwx.js";
import { functionSeed, makeChallenge, normalizeUsername, toHex } from "../login/puzzle.js";
import { CHUNK, autoListen, listen } from "../login/solver.js";
import { SolverPool } from "../login/solver_pool.js";

const read = (path) => readFileSync(new URL(path, import.meta.url));
const WASM = read("../../vendor/hashwx/hashwx.wasm");
const module = await WebAssembly.compile(WASM);
// Checked by the server in core/tests/test_login_puzzle.py as well
const PROOF = JSON.parse(read("../../../core/tests/login_proof.json"));

/** Runs the real solver in the page. */
class LocalWorker {
  static urls = [];

  constructor(url, { type }) {
    assert.equal(type, "module");
    LocalWorker.urls.push(url);
    this.isTerminated = false;
    this.tasks = [];
    this.scope = new window.EventTarget();
    this.scope.postMessage = (data) => setImmediate(() => this.onmessage({ data }));
    this.scope.WorkerGlobalScope = true;
    autoListen(this.scope);
  }

  postMessage(data) {
    this.tasks.push(data);
    this.scope.dispatchEvent(Object.assign(new Event("message"), { data }));
  }

  terminate() {
    this.isTerminated = true;
  }
}

const pool = (cores) => new SolverPool("/solver.js", module, { WorkerClass: LocalWorker, cores });
const puzzle = (values) => ({ ...PROOF, perFunction: 65536, ...values });

describe("HashWX", () => {
  it("gives the hashes of the test vectors", () => {
    const hashwx = new HashWX(module);
    const seed = new TextEncoder().encode("This is a test seed for hashwx\0\0");
    hashwx.make(seed);
    assert.equal(hashwx.hash(0n), 0x973684176f8ee362n);
    assert.equal(hashwx.hash(123456n), 0x401983bb07d69b07n);
  });
});

describe("sign-in puzzle", () => {
  it("reads the username like the server", () => {
    assert.equal(normalizeUsername("  \uff41lice "), "alice");
    assert.equal(toHex(new Uint8Array([0, 10, 255])), "000aff");
  });
});

describe("sign-in solver", () => {
  /** The answer to a task; every look at the clock is `step` ms later. */
  async function ask(step, task) {
    let time = 0;
    const scope = new window.EventTarget();
    const answer = new Promise((resolve) => (scope.postMessage = resolve));
    listen(scope, () => (time += step));
    const challenge = await makeChallenge(PROOF.seed, PROOF.username, PROOF.nonce);
    for (const data of [{ module }, { id: 1, challenge, counter: 0, perFunction: 65536, time: 100, ...task }]) {
      scope.dispatchEvent(Object.assign(new Event("message"), { data }));
    }
    return answer;
  }

  it("stops when the time is over", async () => {
    // Looks at the clock after 30, 60 and 90 ms, the next one is too late
    assert.deepEqual(await ask(30, { effort: 2 ** 60 }), {
      id: 1,
      isSolved: false,
      counter: 3 * CHUNK,
      tried: 3 * CHUNK,
    });
  });

  it("stops at the end of the counters that share a function", async () => {
    const { isSolved, counter, tried } = await ask(0, { effort: 2 ** 60, counter: 205, perFunction: 100 });
    assert.deepEqual([isSolved, counter, tried], [false, 300, 95]);
  });

  it("does nothing outside of a worker", () => {
    autoListen({});
  });
});

describe("solver pool", () => {
  it("finds the proof that the server accepts", async () => {
    const solver = pool(1);
    assert.equal(await solver.solve(puzzle(), { budget: 60000 }), PROOF.counter);
    // It is a valid one, and the first
    const hashwx = new HashWX(module);
    const challenge = await makeChallenge(PROOF.seed, PROOF.username, PROOF.nonce);
    hashwx.make(await functionSeed(challenge, 0));
    const limit = 2n ** 64n / BigInt(PROOF.effort);
    const isSolution = (_, counter) => hashwx.hash(BigInt(counter)) < limit;
    assert.equal(Array.from({ length: PROOF.counter + 1 }, isSolution).indexOf(true), PROOF.counter);
  });

  it("gives every worker other functions", async () => {
    const solver = pool(3);
    const progress = [];
    const options = { budget: 300, onProgress: (tried) => progress.push(tried) };
    assert.equal(await solver.solve(puzzle({ effort: 2 ** 60, perFunction: 64 }), options), null);
    solver.workers.forEach(({ worker }, index) => {
      const functions = worker.tasks.slice(1, 4).map(({ counter }) => counter / 64);
      assert.deepEqual(functions, [index, index + 3, index + 6]);
    });
    assert.deepEqual(progress.slice(0, 3), [64, 128, 192]);
    assert.ok(solver.rate > 0);
    solver.close();
    assert.ok(solver.workers.every(({ worker }) => worker.isTerminated));
  });

  it("goes on with the same function after a slice of time", async () => {
    class Slow extends LocalWorker {
      postMessage({ id, counter }) {
        this.tasks.push(counter);
        if (id) {
          setImmediate(() => this.onmessage({ data: { id, isSolved: id === 3, counter: counter + 5, tried: 5 } }));
        }
      }
    }
    const solver = new SolverPool("/solver.js", module, { WorkerClass: Slow, cores: 1 });
    assert.equal(await solver.solve(puzzle(), { budget: 60000 }), 15);
    assert.deepEqual(solver.workers[0].worker.tasks.slice(1), [0, 5, 10]);
  });

  it("stops when it is aborted", async () => {
    const controller = new AbortController();
    const onProgress = () => controller.abort();
    const options = { budget: 60000, signal: controller.signal, onProgress };
    assert.equal(await pool(1).solve(puzzle({ effort: 2 ** 60, perFunction: 64 }), options), null);
  });

  it("measures the hash rate once", async () => {
    const solver = pool(1);
    const rate = await solver.measure(65536);
    assert.ok(rate > 0);
    const { length } = solver.workers[0].worker.tasks;
    assert.equal(await solver.measure(65536), rate);
    assert.equal(solver.workers[0].worker.tasks.length, length);
  });

  it("loads the module and starts the workers of the page", async () => {
    const loaded = [];
    const fetchFn = async (url) => {
      loaded.push(url);
      return new Response(WASM);
    };
    LocalWorker.urls.length = 0;
    globalThis.Worker = LocalWorker;
    try {
      const solver = await SolverPool.create("/solver.js", "/hashwx.wasm", { fetchFn });
      assert.equal(solver.workers.length, navigator.hardwareConcurrency);
    } finally {
      delete globalThis.Worker;
    }
    assert.deepEqual(loaded, ["/hashwx.wasm"]);
    assert.equal(LocalWorker.urls[0], "/solver.js");
  });

  it("fails if a worker cannot run", async () => {
    class Broken extends LocalWorker {
      postMessage({ id }) {
        if (id) {
          this.onerror();
        }
      }
    }
    await assert.rejects(new SolverPool("/solver.js", module, { WorkerClass: Broken, cores: 1 }).measure(64));
  });
});
