import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { nextEffort, signIn } from "../login/client.js";

const SEED = "ab".repeat(32);
const PARAMS = {
  seed: SEED,
  nonces_per_function: 64,
  suggested_effort: 0,
  smallest_effort: 16,
  solving_budget: 60,
  resend_pause: 2,
};
const REDIRECT = [200, { redirect: "/live/" }];
const INVALID = [400, { error: "Invalid." }];
const busy = (suggested = 0) => [503, { error: "Busy.", suggested_effort: suggested }];
const never = () => new Promise(() => {});

/**
 * Sign in at a server that gives these answers to the attempts. `params` are the ones that differ from PARAMS, `solve`
 * returns the counter. A refused attempt is only sent again if `wait` calls back.
 */
async function run(answers, { params = {}, solve = async () => 7, rate = 1000, wait = () => {}, ...options } = {}) {
  const attempts = [];
  const progress = [];
  const solver = {
    puzzles: [],
    isClosed: false,
    rate,
    measure: async () => rate,
    solve: async (puzzle, { budget, signal, onProgress }) => {
      solver.puzzles.push({ ...puzzle, budget: Math.round(budget / 1000) });
      onProgress(5);
      return solve(puzzle, signal);
    },
    close: () => (solver.isClosed = true),
  };
  const fetchFn = async (url, { method, headers, body }) => {
    assert.equal(headers.Accept, "application/json");
    if (url === "/params/") {
      return { status: 200, json: async () => ({ ...PARAMS, ...params }) };
    }
    assert.equal(method, "POST");
    attempts.push(Object.fromEntries(body));
    const [status, data] = answers.shift();
    return { status, json: async () => data };
  };
  const fields = new FormData();
  fields.set("username", " Alice ");
  fields.set("password", "pw");
  const result = await signIn(fields, {
    url: "/login/",
    paramsUrl: "/params/",
    createSolver: async () => solver,
    onProgress: (value) => progress.push(value),
    fetchFn,
    wait,
    ...options,
  });
  return { result, attempts, progress, solver };
}

const efforts = (attempts) => attempts.map(({ effort }) => Number(effort));

describe("next effort", () => {
  const limits = { suggested: 0, smallest: 16, affordable: 1000 };

  it("starts with the smallest step and doubles", () => {
    assert.equal(nextEffort(0, limits), 16);
    assert.equal(nextEffort(16, limits), 32);
    assert.equal(nextEffort(16, { ...limits, suggested: 128 }), 128);
  });

  it("does not give up because of a suggestion alone", () => {
    assert.equal(nextEffort(0, { ...limits, suggested: 2 ** 40 }), 128);
    assert.equal(nextEffort(256, { ...limits, suggested: 2 ** 40 }), 512);
  });

  it("gives up when the next puzzle takes longer than the budget", () => {
    assert.equal(nextEffort(512, limits), null);
    assert.equal(nextEffort(16, { ...limits, suggested: 64, affordable: -1 }), null);
  });
});

describe("sign-in", () => {
  it("sends no proof if none is suggested", async () => {
    const { result, attempts, progress, solver } = await run([REDIRECT]);
    assert.deepEqual(result, REDIRECT[1]);
    assert.deepEqual(attempts, [{ username: " Alice ", password: "pw", effort: "0" }]);
    assert.deepEqual(progress, [null]);
    assert.deepEqual(solver.puzzles, []);
  });

  it("solves a puzzle of the suggested effort", async () => {
    const { attempts, progress, solver } = await run([REDIRECT], { params: { suggested_effort: 32 } });
    const [{ nonce, ...proof }] = attempts;
    assert.match(nonce, /^[0-9a-f]{32}$/);
    assert.deepEqual(proof, { username: " Alice ", password: "pw", effort: "32", seed: SEED, counter: "7" });
    const puzzle = { seed: SEED, username: "Alice", nonce, effort: 32, perFunction: 64, budget: 60 };
    assert.deepEqual(solver.puzzles, [puzzle]);
    assert.deepEqual(progress, [{ effort: 32, tried: 0, rate: 1000 }, { effort: 32, tried: 5, rate: 1000 }, null]);
    assert.ok(solver.isClosed);
  });

  it("raises the effort with a new nonce while the server is busy", async () => {
    const { result, attempts, solver } = await run([busy(), busy(), busy(256), REDIRECT]);
    assert.deepEqual(result, REDIRECT[1]);
    assert.deepEqual(efforts(attempts), [0, 16, 32, 256]);
    assert.equal(new Set(solver.puzzles.map(({ nonce }) => nonce)).size, 3);
  });

  it("gives up when the next puzzle takes longer than the budget", async () => {
    const { result, attempts, solver } = await run([busy(), busy(), busy()], { rate: 1 });
    assert.deepEqual(result, { error: "Busy." });
    assert.deepEqual(efforts(attempts), [0, 16, 32]);
    assert.ok(solver.isClosed);
  });

  it("counts the time of all puzzles", async (t) => {
    let time = 0;
    t.mock.method(performance, "now", () => time);
    const solve = async () => {
      time += 25000;
      return 7;
    };
    const { solver, attempts } = await run([busy(), busy(), busy(), busy()], { solve });
    assert.deepEqual(
      solver.puzzles.map(({ budget }) => budget),
      [60, 35, 10],
    );
    assert.deepEqual(efforts(attempts), [0, 16, 32, 64]);
  });

  it("gives up when a puzzle was not solved in time", async () => {
    const solve = async () => null;
    const { result, attempts } = await run([busy()], { solve });
    assert.deepEqual(result, { error: "Busy." });
    assert.deepEqual(efforts(attempts), [0]);
    // The first attempt is sent anyway
    const first = await run([REDIRECT], { solve, params: { suggested_effort: 32 } });
    assert.deepEqual([first.result, efforts(first.attempts)], [REDIRECT[1], [0]]);
  });

  it("solves again, once, if the proof was not accepted", async () => {
    const { result, attempts } = await run([busy(), INVALID, busy(), INVALID, INVALID]);
    assert.deepEqual(result, INVALID[1]);
    assert.deepEqual(efforts(attempts), [0, 16, 16, 32, 32]);
  });

  it("signs in without a proof if the browser cannot solve puzzles", async () => {
    const createSolver = async () => {
      throw new Error("No WebAssembly");
    };
    const { result, attempts } = await run([busy()], { createSolver, params: { suggested_effort: 32 } });
    assert.deepEqual(result, { error: "Busy." });
    assert.deepEqual(efforts(attempts), [0]);
  });

  it("starts with an attempt without a proof if it can afford none", async () => {
    const { attempts } = await run([REDIRECT], { rate: 0.1, params: { suggested_effort: 32 } });
    assert.deepEqual(efforts(attempts), [0]);
  });

  it("returns the error of wrong credentials", async () => {
    const { result } = await run([[401, { error: "Wrong." }]]);
    assert.deepEqual(result, { error: "Wrong." });
  });
});

describe("refused attempt", () => {
  it("is sent again while the next puzzle is solved", async () => {
    const pauses = [];
    const signals = [];
    const solve = ({ effort }, signal) => {
      signals.push(signal);
      return effort === 16 ? 7 : never();
    };
    const wait = (callback, ms) => {
      pauses.push(ms);
      if (signals.length === 2) {
        callback();
      }
    };
    const { result, attempts } = await run([busy(), busy(), busy(), REDIRECT], { solve, wait });
    assert.deepEqual(result, REDIRECT[1]);
    assert.deepEqual(efforts(attempts), [0, 16, 16, 16]);
    assert.equal(new Set(attempts.slice(1).map(({ nonce }) => nonce)).size, 1); // The same proof
    assert.ok(pauses.every((ms) => ms >= 1500 && ms <= 2500));
    assert.ok(signals.every(({ aborted }) => aborted)); // The answer ends the solving
  });

  it("is not sent any more once the next proof is ready", async () => {
    const callbacks = [];
    const { attempts } = await run([busy(), REDIRECT], { wait: (callback) => callbacks.push(callback) });
    callbacks.forEach((callback) => callback());
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(efforts(attempts), [0, 16]);
  });

  it("is left to the next proof if it has expired", async () => {
    let finish;
    const solve = () => new Promise((resolve) => (finish = resolve));
    const wait = (callback) => {
      callback();
      setImmediate(() => finish(7));
    };
    const { result, attempts } = await run([busy(), INVALID, REDIRECT], { solve, wait });
    assert.deepEqual(result, REDIRECT[1]);
    assert.deepEqual(efforts(attempts), [0, 0, 16]);
  });
});
