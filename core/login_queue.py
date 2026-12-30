"""
The queue of the sign-in attempts: at most one password is checked per second, for all users and clients together, and
the attempt that proves the most work is checked first.

The limit keeps passwords from being guessed fast, whatever the attacker owns. It counts neither per client address (the
web interface runs behind a proxy, and an attacker has many addresses) nor per account: a limit per account could be
used up by anyone, which would keep its user from signing in. Instead, a user whose attempt is crowded out solves a
puzzle and is served before the attempts that proved less work. This is the puzzle auction of Wang and Reiter (2003),
see :mod:`core.login_puzzle` for the paper and the puzzle.

An attacker who outbids everybody all the time can still keep users from signing in, but has to work for it all the
time and gets no more guesses than the limit allows.

The queue is kept in memory, for the single process and its event loop: several processes would multiply the limit.
"""

import asyncio
import itertools
import logging
from bisect import insort
from dataclasses import dataclass, field
from statistics import median_low

from django.conf import settings

from core.login_puzzle import InvalidProof, LoginPuzzle, Proof, next_step

logger = logging.getLogger(__name__)


class Busy(Exception):
    """The attempt was not served: the password was not checked."""


class EffortPublisher:
    """
    Suggests the effort for the next attempts, from the attempts of the last `window` seconds.

    The suggestion is the only thing a client learns about the others, so it stays the same for a whole window and
    describes the one before. It is 0 unless attempts were crowded out or had to wait, else the first step above the
    median effort of the attempts that were served. An attempt that arrived in the window before does not count as
    crowded out or waiting: the end of a flood would be taken for another one.

    The windows are closed when the publisher is used, there is no timer.

    Parameters
    ----------
    window: float
        The length of a window in seconds.
    smallest_effort: int
        The smallest step, see :class:`core.login_puzzle.LoginPuzzle`.
    """

    def __init__(self, window: float, smallest_effort: int) -> None:
        self.window = window
        self.smallest_effort = smallest_effort
        self.reset()

    def reset(self) -> None:
        """Start over, e.g. between tests."""
        self._start: float | None = None
        self._served: list[int] = []
        self._busy = 0
        self._is_contended = False
        self._suggested = 0

    def suggested(self, now: float) -> int:
        """The effort to suggest at the time `now`."""
        if self._start is None:
            self._start = now
        windows = int((now - self._start) // self.window)
        if windows:
            self._close()
            if windows > 1:
                self._close()  # Nothing happened in the window after it
            self._start += windows * self.window
        return self._suggested

    def _close(self) -> None:
        """Set the suggestion from the window that has ended."""
        if self._is_contended:
            typical = median_low(self._served) if self._served else 0
            self._suggested = next_step(typical, self.smallest_effort)
            logger.warning(
                "web: many sign-in attempts at once: %d checked, %d not checked, suggested effort is now %d",
                len(self._served),
                self._busy,
                self._suggested,
            )
        else:
            self._suggested = 0
        self._served, self._busy, self._is_contended = [], 0, False

    def served(self, effort: int, arrived: float, waited: bool, now: float) -> None:
        """Count an attempt that was served; `waited` if it had to wait for others."""
        self.suggested(now)
        self._served.append(effort)
        self._is_contended = self._is_contended or waited and self._is_new(arrived)

    def crowded_out(self, arrived: float, now: float) -> None:
        """Count an attempt that was not served."""
        self.suggested(now)
        self._busy += 1
        self._is_contended = self._is_contended or self._is_new(arrived)

    def _is_new(self, arrived: float) -> bool:
        """Whether an attempt arrived in the current window."""
        return self._start is not None and arrived >= self._start


@dataclass(order=True)
class Attempt:
    """A waiting attempt. The order is the one of the queue: by effort, the oldest first among equals."""

    negative_effort: int
    number: int
    proof: Proof = field(compare=False)
    arrived: float = field(compare=False)
    turn: asyncio.Future[bool] = field(compare=False)  # True: it is served, False: it is crowded out


class LoginQueue:  # pylint: disable=too-many-instance-attributes
    """
    Serves the attempts at a fixed rate, the highest effort first.

    A proof is used up when its attempt is served. An attempt that was crowded out or waited too long can be sent again
    with the same proof, but a proof never waits twice at the same time.

    Parameters
    ----------
    interval: float
        The time in seconds between two attempts that are served.
    capacity: int
        The number of attempts that can wait. Of more, the one that would be served last is crowded out.
    max_wait: float
        The time in seconds after which a waiting attempt is given up.
    publisher: EffortPublisher
        Told about every attempt.
    """

    def __init__(self, interval: float, capacity: int, max_wait: float, publisher: EffortPublisher) -> None:
        self.interval = interval
        self.capacity = capacity
        self.max_wait = max_wait
        self.publisher = publisher
        self._numbers = itertools.count()
        self._timer: asyncio.TimerHandle | None = None
        self._waiting: list[Attempt] = []  # Sorted: the first is served next, the last is crowded out first
        self._next_slot = 0.0

    async def wait_turn(self, proof: Proof) -> None:
        """
        Wait until the attempt may check its password, once. Returns at once if nobody else is waiting and the last
        attempt was served long enough ago.

        Parameters
        ----------
        proof: Proof
            The proof of the attempt, checked with :meth:`core.login_puzzle.LoginPuzzle.check`.

        Raises
        ------
        InvalidProof
            If the proof was used before or is waiting already.
        Busy
            If the attempt was crowded out or waited too long.
        """
        loop = asyncio.get_running_loop()
        if proof.is_used or proof.effort and any(waiting.proof == proof for waiting in self._waiting):
            raise InvalidProof("used or waiting")
        attempt = Attempt(-proof.effort, next(self._numbers), proof, loop.time(), loop.create_future())
        insort(self._waiting, attempt)
        self._serve()
        if len(self._waiting) > self.capacity:
            self._waiting.pop().turn.set_result(False)
        expiry = loop.call_later(self.max_wait, self._expire, attempt)
        try:
            is_served = await attempt.turn
        finally:
            expiry.cancel()
            # Still waiting if the request was cancelled, e.g. because the client closed the connection
            if attempt in self._waiting:
                self._waiting.remove(attempt)
            if not self._waiting:
                self._stop_timer()
        if not is_served:
            self.publisher.crowded_out(attempt.arrived, loop.time())
            raise Busy

    def _serve(self) -> None:
        """Serve the first attempt if its time has come, and come back for the next one."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        # A cancelled request (the client closed the connection) stays in the list until its task runs again
        self._waiting = [attempt for attempt in self._waiting if not attempt.turn.done()]
        if self._waiting and now >= self._next_slot:
            attempt = self._waiting.pop(0)
            attempt.proof.use()
            self._next_slot = now + self.interval
            waited = now - attempt.arrived > 2 * self.interval
            self.publisher.served(attempt.proof.effort, attempt.arrived, waited, now)
            attempt.turn.set_result(True)
        self._stop_timer()
        if self._waiting:
            self._timer = loop.call_at(self._next_slot, self._serve)

    def _expire(self, attempt: Attempt) -> None:
        """Give up an attempt that waited too long, unless it got its answer or was cancelled at the same moment."""
        if not attempt.turn.done():
            self._waiting.remove(attempt)
            attempt.turn.set_result(False)

    def _stop_timer(self) -> None:
        """Don't come back for the next attempt."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def reset(self) -> None:
        """Let the next attempt pass at once and forget the suggestion, e.g. between tests."""
        self._next_slot = 0.0
        self.publisher.reset()


# The sign-in (web.views.login), see LOGIN_* in config/settings.py
LOGIN_PUZZLE = LoginPuzzle(settings.LOGIN_SMALLEST_EFFORT, settings.LOGIN_SEED_LIFETIME)
LOGIN_QUEUE = LoginQueue(
    1 / settings.LOGIN_RATE,
    settings.LOGIN_QUEUE_CAPACITY,
    settings.LOGIN_MAX_WAIT,
    EffortPublisher(settings.LOGIN_EFFORT_WINDOW, settings.LOGIN_SMALLEST_EFFORT),
)
