"""Helpers for the tests of the sign-in queue: a solver for the puzzles and an event loop with a simulated clock."""

import asyncio
import itertools
import selectors
from unittest import mock

from core.login_puzzle import make_challenge, meets_effort
from core.login_queue import LOGIN_PUZZLE, LOGIN_QUEUE


def solve(seed, username, effort, nonce=b"\x01" * 16):
    """The fields of a proof for the hexadecimal `seed`."""
    challenge = make_challenge(bytes.fromhex(seed), username, nonce)
    counter = next(counter for counter in itertools.count() if meets_effort(challenge, counter, effort))
    return {"effort": str(effort), "seed": seed, "nonce": nonce.hex(), "counter": str(counter)}


def reset_login(test):
    """Start with an idle queue that serves every attempt at once, and puzzles that are solved at once."""
    for target, name, value in (
        (LOGIN_QUEUE, "interval", 0.0),
        (LOGIN_PUZZLE, "smallest_effort", 4),
        (LOGIN_QUEUE.publisher, "smallest_effort", 4),
    ):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        test.addCleanup(patcher.stop)
    for part in (LOGIN_QUEUE, LOGIN_PUZZLE):
        part.reset()
        test.addCleanup(part.reset)


class SimulatedSelector(selectors.DefaultSelector):  # pylint: disable=too-many-ancestors
    """Lets the simulated time pass instead of waiting."""

    now = 0.0

    def select(self, timeout=None):
        """Return the events that are there. Without any, the time jumps to the end of the timeout."""
        events = super().select(0)
        if not events and timeout:
            self.now += timeout
        return events


class SimulatedLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer instead of waiting for it."""

    def __init__(self):
        self.clock = SimulatedSelector()
        super().__init__(self.clock)

    def time(self):
        """The simulated time in seconds."""
        return self.clock.now


def run_simulated(main):
    """Run the coroutine `main` in a :class:`SimulatedLoop`."""
    with asyncio.Runner(loop_factory=SimulatedLoop) as runner:
        return runner.run(main)
