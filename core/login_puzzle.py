"""
The puzzles of the sign-in: a client proves work to be served before the clients that proved less.

The scheme is the puzzle auction of XiaoFeng Wang and Michael K. Reiter, "Defending against denial-of-service attacks
with puzzle auctions", Proceedings of the IEEE Symposium on Security and Privacy, 2003, pages 78-92,
https://doi.org/10.1109/SECPRI.2003.1199329. In the paper a client bids for service by the difficulty of the puzzle it
chooses to solve, and the server serves the highest bid first. The paper applies the auction to TCP connections, here
it is applied to the sign-in attempts (:mod:`core.login_queue`).

The puzzle is HashWX (:mod:`core.hashwx`), used like its author recommends. A proof for the effort ``e`` is a counter
for which::

    HashWX(function seed, counter) < 2^64 / e
    function seed = SHA256(challenge || counter // NONCES_PER_FUNCTION)
    challenge = SHA256(seed || username || nonce)

The seed (32 bytes) comes from the server and the nonce (16 bytes) is random. In the challenge, every field is preceded
by its length (4 bytes, big-endian). The number of the function has 8 bytes (little-endian). Finding the counter takes
``e`` hashes on average, checking it takes one. The client side is ``static/js/login/solver.js``.
"""

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field

from core.hashwx import HASHWX

SEED_SIZE = 32
NONCE_SIZE = 16
# How many counters share a function. A browser compiles every function, which takes as long as many hashes.
NONCES_PER_FUNCTION = 65536


class InvalidProof(Exception):
    """The proof is malformed, does not meet its effort, is used or waiting, or belongs to a seed that has expired."""


@dataclass(eq=False)
class Seed:
    """A seed, when it was made, and the nonces of the proofs whose password was checked."""

    created: float
    value: bytes = field(default_factory=lambda: secrets.token_bytes(SEED_SIZE))
    used: set[bytes] = field(default_factory=set)


@dataclass(frozen=True)
class Proof:
    """
    The proven effort of an attempt. Without a proof the effort is 0 and there is no seed. Two proofs are the same if
    the seed and the nonce are: one solution also solves the puzzle for every smaller effort.
    """

    effort: int = field(default=0, compare=False)
    seed: Seed | None = None
    nonce: bytes = b""

    @property
    def is_used(self) -> bool:
        """Whether a password was checked for this proof."""
        return self.seed is not None and self.nonce in self.seed.used

    def use(self) -> None:
        """Spend the proof on a password check."""
        if self.seed is not None:
            self.seed.used.add(self.nonce)


def is_step(effort: int, smallest: int) -> bool:
    """Whether `effort` is one of the steps a client can bid: `smallest` times a power of two."""
    return effort >= smallest and effort % smallest == 0 and (effort // smallest).bit_count() == 1


def next_step(effort: int, smallest: int) -> int:
    """The first step above `effort`."""
    step = smallest
    while step <= effort:
        step *= 2
    return step


def make_challenge(seed: bytes, username: str, nonce: bytes) -> bytes:
    """The challenge of a puzzle, see the module."""
    fields = (seed, username.encode(), nonce)
    return hashlib.sha256(b"".join(len(value).to_bytes(4) + value for value in fields)).digest()


def meets_effort(challenge: bytes, counter: int, effort: int) -> bool:
    """Whether the counter solves the puzzle, see the module. Costs one hash."""
    function = hashlib.sha256(challenge + (counter // NONCES_PER_FUNCTION).to_bytes(8, "little")).digest()
    return HASHWX.hash(function, counter) * effort < 1 << 64


class LoginPuzzle:
    """
    Hands out the seeds and checks the proofs. Everything is kept in memory, for the single process.

    A seed is replaced after `seed_lifetime` seconds, and the previous one stays valid, so a proof can be stored for
    twice the lifetime at most. The seeds are replaced when they are used, there is no timer.

    Parameters
    ----------
    smallest_effort: int
        The smallest effort of a proof. The others are this one times a power of two: to outbid another client takes
        twice its work, not one hash more.
    seed_lifetime: float
        The time in seconds after which the seed is replaced.
    """

    def __init__(self, smallest_effort: int, seed_lifetime: float) -> None:
        self.smallest_effort = smallest_effort
        self.seed_lifetime = seed_lifetime
        self._current: Seed | None = None
        self._previous: Seed | None = None

    def seed(self, now: float) -> Seed:
        """The seed for new puzzles at the time `now`."""
        current = self._current
        if current is None or now - current.created >= 2 * self.seed_lifetime:
            self._previous, current = None, Seed(now)
        elif now - current.created >= self.seed_lifetime:
            # As if it had been replaced in time, so that the lifetime of the previous one does not start over
            self._previous, current = current, Seed(current.created + self.seed_lifetime)
        self._current = current
        return current

    def check(self, username: str, fields: Mapping[str, str], now: float) -> Proof:
        """
        Check the proof of an attempt. This does not use it up, see :class:`core.login_queue.LoginQueue`.

        Parameters
        ----------
        username: str
            The name the client signs in with, normalized like the login form does it.
        fields: Mapping
            The fields of the request: ``effort`` and ``counter`` (decimal), ``seed`` and ``nonce`` (hexadecimal).
            Without an effort, or with the effort 0, the others are not read.
        now: float
            The current time in seconds.

        Raises
        ------
        InvalidProof
            If the proof is not accepted.
        """
        try:
            effort = int(fields.get("effort") or 0)
            if effort == 0:
                return Proof()
            value, nonce = bytes.fromhex(fields["seed"]), bytes.fromhex(fields["nonce"])
            counter = int(fields["counter"])
        except (KeyError, ValueError) as exc:
            raise InvalidProof("malformed") from exc
        if len(nonce) != NONCE_SIZE or not 0 <= counter < 1 << 64 or not is_step(effort, self.smallest_effort):
            raise InvalidProof("malformed")
        seed = next((seed for seed in (self.seed(now), self._previous) if seed and seed.value == value), None)
        if seed is None:
            raise InvalidProof("expired")
        if not meets_effort(make_challenge(value, username, nonce), counter, effort):
            raise InvalidProof("effort not met")
        return Proof(effort, seed, nonce)

    def reset(self) -> None:
        """Forget the seeds and the used proofs, e.g. between tests."""
        self._current = self._previous = None
