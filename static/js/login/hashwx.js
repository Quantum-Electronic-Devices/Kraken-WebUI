/**
 * HashWX, the hash function of the sign-in puzzles: runs the reference build static/vendor/hashwx/hashwx.wasm. Every
 * seed gives another function, which the build turns into a small WebAssembly module of its own. That takes a moment,
 * so a function is used for many hashes. The server runs the same file, see core/hashwx.py.
 */

/** The type of a context whose functions are compiled. */
const COMPILED = 1;

export class HashWX {
  /** `module` is the compiled hashwx.wasm. */
  constructor(module) {
    this.library = new WebAssembly.Instance(module, {}).exports;
    this.library._initialize();
    this.context = this.library.hashwx_alloc(COMPILED);
    this.registers = this.library.hashwx_registers(this.context);
    this.scratchpad = this.library.hashwx_memory(this.context);
    this.run = null;
  }

  /** Use the function of the 32-byte `seed` from now on. */
  make(seed) {
    const { memory, ...library } = this.library;
    const seedAt = library.hashwx_seed(this.context);
    new Uint8Array(memory.buffer, seedAt, seed.length).set(seed);
    library.hashwx_make(this.context, seedAt);
    const size = library.hashwx_module_size(this.context);
    const code = new Uint8Array(memory.buffer, library.hashwx_module(this.context), size);
    this.run = new WebAssembly.Instance(new WebAssembly.Module(code), { env: { memory } }).exports.exec;
  }

  /** The hash of `nonce`, both unsigned 64-bit integers (BigInt). */
  hash(nonce) {
    this.library.hashwx_exec_begin(this.context, nonce);
    this.run(this.registers, this.scratchpad);
    return BigInt.asUintN(64, this.library.hashwx_exec_final(this.context));
  }
}
