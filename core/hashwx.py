"""
HashWX, the hash function of the puzzles of the sign-in (:mod:`core.login_puzzle`).

HashWX by tevador (https://github.com/tevador/hashwx) was made for puzzles that browsers solve. Every seed gives another
function, a random program with branches and memory accesses, which graphics cards run hardly faster than processors.
The server runs the same WebAssembly file as the browser (``static/js/login/hashwx.js``), so that both agree.
"""

from typing import Any

import wasmtime
from django.conf import settings

MODULE = settings.BASE_DIR / "static" / "vendor" / "hashwx" / "hashwx.wasm"
SEED_SIZE = 32
# The type of a context that runs the programs without compiling them: faster for a single hash per seed
INTERPRETED = 0


class HashWX:
    """The WebAssembly module. It has one context, so it must only be used from the event loop."""

    def __init__(self) -> None:
        engine = wasmtime.Engine()
        self._store = wasmtime.Store(engine)
        exports = wasmtime.Instance(self._store, wasmtime.Module.from_file(engine, str(MODULE)), []).exports(
            self._store
        )
        self._memory: Any = exports["memory"]
        self._make: Any = exports["hashwx_make"]
        self._exec: Any = exports["hashwx_exec"]
        initialize: Any = exports["_initialize"]
        allocate: Any = exports["hashwx_alloc"]
        get_seed: Any = exports["hashwx_seed"]
        initialize(self._store)
        self._context = allocate(self._store, INTERPRETED)
        self._seed = get_seed(self._store, self._context)

    def hash(self, seed: bytes, nonce: int) -> int:
        """The hash of `nonce` by the function of the 32-byte `seed`. Both numbers are unsigned 64-bit integers."""
        self._memory.write(self._store, seed, self._seed)
        self._make(self._store, self._context, self._seed)
        # WebAssembly has no unsigned integers
        signed = int.from_bytes(nonce.to_bytes(8), signed=True)
        return int(self._exec(self._store, self._context, signed)) % (1 << 64)


HASHWX = HashWX()
