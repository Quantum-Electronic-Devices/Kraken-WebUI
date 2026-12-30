"""Tests of the queue of the sign-in attempts (core.login_queue), with a simulated clock."""

import asyncio
import itertools

from django.test import SimpleTestCase

from core.login_puzzle import InvalidProof, Proof, Seed
from core.login_queue import Busy, EffortPublisher, LoginQueue
from core.tests.login_helpers import run_simulated

STEP = 16
SEED = Seed(0.0)
NONCES = itertools.count()


def make_proof(effort):
    """Another proof of the effort."""
    return Proof(effort, SEED, next(NONCES).to_bytes(16)) if effort else Proof()


class QueueTestCase(SimpleTestCase):
    """One attempt per second, three can wait, for five seconds at most."""

    capacity = 3
    max_wait = 5.0

    def setUp(self):
        self.publisher = EffortPublisher(60.0, STEP)
        self.queue = LoginQueue(1.0, self.capacity, self.max_wait, self.publisher)
        self.served: list[tuple[str, float]] = []  # The attempts whose password is checked, and when
        self.busy: list[tuple[str, float]] = []
        self.invalid: list[tuple[str, float]] = []

    async def attempt(self, name, effort=0, after=0.0):
        """Send an attempt `after` seconds, with a new proof of `effort` or the given one, and record its answer."""
        loop = asyncio.get_running_loop()
        await asyncio.sleep(after)
        try:
            await self.queue.wait_turn(effort if isinstance(effort, Proof) else make_proof(effort))
        except Busy:
            self.busy.append((name, round(loop.time(), 3)))
        except InvalidProof:
            self.invalid.append((name, round(loop.time(), 3)))
        else:
            self.served.append((name, round(loop.time(), 3)))

    def run_attempts(self, *attempts):
        """Send all attempts, each the arguments of :meth:`attempt`."""

        async def run():
            await asyncio.gather(*(self.attempt(*attempt) for attempt in attempts))

        run_simulated(run())


class LoginQueueTests(QueueTestCase):
    """Who is served, in which order, and who is not."""

    def test_idle(self):
        """Without others, an attempt is served at once, without a proof."""
        self.run_attempts(("alice", 0, 0.5), ("bob", 0, 1.5))
        self.assertEqual(self.served, [("alice", 0.5), ("bob", 1.5)])

    def test_order(self):
        """The highest effort is served first, whatever the order of arrival, the oldest first among equals."""
        self.run_attempts(("first", 0), ("low", STEP), ("high", 4 * STEP), ("low, later", STEP, 0.1))
        self.assertEqual(self.served, [("first", 0), ("high", 1), ("low", 2), ("low, later", 3)])
        self.served.clear()
        self.queue.reset()
        self.run_attempts(("first", 0), ("high", 4 * STEP), ("low", STEP))
        self.assertEqual([name for name, _ in self.served], ["first", "high", "low"])

    def test_full_queue_drops_the_newest_of_the_lowest_effort(self):
        """A higher effort takes the place of the newest attempt with the lowest effort, which is told at once."""
        self.run_attempts(("first",), ("a", STEP), ("b", 0), ("c", 0), ("d", 2 * STEP, 0.5))
        self.assertEqual(self.busy, [("c", 0.5)])
        self.assertEqual([name for name, _ in self.served], ["first", "d", "a", "b"])

    def test_full_queue_of_equals(self):
        """An attempt that proves no more than the waiting ones gets no place in a full queue."""
        self.run_attempts(("first",), *((name, STEP) for name in "abc"), ("d", STEP, 0.5))
        self.assertEqual(self.busy, [("d", 0.5)])

    def test_waits_too_long(self):
        """An attempt that is outbid all the time is given up after the longest wait."""
        self.run_attempts(("first",), ("alice", 0, 0.5), *((f"b{i}", STEP, 0.9 + i) for i in range(6)))
        self.assertEqual(self.busy, [("alice", 5.5)])
        self.assertEqual(len(self.served), 7)

    def test_closed_connection(self):
        """An attempt whose client is gone gives up its place, also if it was the last one."""

        async def run():
            await self.attempt("first")
            gone = asyncio.create_task(self.attempt("gone"))
            waiting = asyncio.create_task(self.attempt("waiting"))
            await asyncio.sleep(0.1)
            gone.cancel()
            await waiting
            last = asyncio.create_task(self.attempt("last"))
            await asyncio.sleep(0.1)
            last.cancel()
            await asyncio.sleep(2)
            await self.attempt("bob")

        run_simulated(run())
        self.assertEqual(self.served, [("first", 0), ("waiting", 1), ("bob", 3.1)])

    def test_closed_connection_at_the_same_moment(self):
        """An attempt whose client leaves while another arrives neither breaks that one nor is served."""

        async def run():
            await self.attempt("first")
            gone = [asyncio.create_task(self.attempt("gone", 2 * STEP)) for _ in range(self.capacity)]
            await asyncio.sleep(0.5)
            for task in gone:
                task.cancel()
            await self.queue.wait_turn(make_proof(STEP))  # Their tasks did not run since
            self.served.append(("alice", asyncio.get_running_loop().time()))

        run_simulated(run())
        self.assertEqual(self.served, [("first", 0), ("alice", 1)])


class ProofTests(QueueTestCase):
    """A proof is used up by the check of a password, not by waiting for it."""

    def test_waits_once(self):
        """A copy of a waiting proof is refused, also with a smaller effort, and is not queued."""
        proof = make_proof(2 * STEP)
        copy = Proof(STEP, proof.seed, proof.nonce)
        self.run_attempts(("first",), ("alice", proof, 0.1), ("copy", proof, 0.2), ("smaller", copy, 0.3))
        self.assertEqual(self.served, [("first", 0), ("alice", 1)])
        self.assertEqual(self.invalid, [("copy", 0.2), ("smaller", 0.3)])

    def test_again_after_busy(self):
        """A proof that was crowded out or waited too long can be sent again."""
        proof = make_proof(STEP)
        others = [(name, 2 * STEP) for name in "abc"]
        self.run_attempts(("first",), ("alice", proof), *others, ("alice", proof, 0.5), ("alice", proof, 1.5))
        self.assertEqual(self.busy, [("alice", 0), ("alice", 0.5)])
        self.assertEqual(self.served, [("first", 0), ("a", 1), ("b", 2), ("c", 3), ("alice", 4)])

        self.served.clear()
        self.busy.clear()
        self.queue.reset()
        proof = make_proof(STEP)
        later = [(f"b{i}", 2 * STEP, 0.9 + i) for i in range(6)]
        self.run_attempts(("first",), ("alice", proof, 0.5), *later, ("alice", proof, 6.0))
        self.assertEqual(self.busy, [("alice", 5.5)])
        self.assertEqual(self.served[-1][0], "alice")

    def test_used_once(self):
        """A proof whose password was checked is refused."""
        proof = make_proof(STEP)
        self.run_attempts(("alice", proof), ("again", proof, 5.0))
        self.assertEqual((self.served, self.invalid), ([("alice", 0)], [("again", 5)]))

    def test_parallel_copies(self):
        """Of fifty copies sent at the same time, one is served."""
        for others in (0, 1):
            with self.subTest(others=others):
                self.served.clear()
                self.queue.reset()
                proof = make_proof(STEP)
                self.run_attempts(*(("other",) for _ in range(others)), *(("alice", proof) for _ in range(50)))
                self.assertEqual([name for name, _ in self.served], ["other"] * others + ["alice"])
        self.assertEqual(len(self.invalid), 98)


class FloodTests(QueueTestCase):
    """100 attempts per second without a proof, for a minute."""

    capacity = 20
    max_wait = 20.0

    def test_flood(self):
        """At most one password per second is checked; an attempt with the smallest proof is served next."""
        flood = [(f"mallory{number}", 0, number / 100) for number in range(6000)]
        with self.assertLogs("core.login_queue", "WARNING") as logs:
            self.run_attempts(*flood, ("alice", STEP, 30.5), ("bob", 0, 61.0))
        checked = [name for name, time in self.served if time < 60]
        self.assertIn(len(checked), (60, 61))
        self.assertIn(("alice", 31), self.served)
        self.assertEqual(len(logs.output), 1)  # Not one line per attempt
        self.assertGreaterEqual(self.publisher.suggested(61), STEP)


class EffortPublisherTests(SimpleTestCase):
    """The suggested effort."""

    def setUp(self):
        self.publisher = EffortPublisher(60.0, STEP)
        self.publisher.suggested(1000)  # The first window starts

    def test_quiet(self):
        """Attempts that nobody had to wait for suggest no effort, whatever they proved."""
        self.publisher.served(STEP, 1010, False, 1010)
        self.assertEqual(self.publisher.suggested(1060), 0)

    def test_contended(self):
        """The suggestion is the first step above the median, for the whole window after the contended one."""
        with self.assertLogs("core.login_queue", "WARNING"):
            for effort in (0, STEP, STEP, 2 * STEP, 64 * STEP):
                self.publisher.served(effort, 1010, False, 1010)
            self.publisher.crowded_out(1010, 1010)
            self.assertEqual(self.publisher.suggested(1059), 0)
            self.assertEqual(self.publisher.suggested(1060), 2 * STEP)
        self.publisher.served(8 * STEP, 1070, False, 1070)
        self.assertEqual(self.publisher.suggested(1119), 2 * STEP)
        self.assertEqual(self.publisher.suggested(1120), 0)  # The last window was quiet

    def test_waiting_is_contention(self):
        """An attempt that had to wait suggests an effort, until a window without any is over."""
        with self.assertLogs("core.login_queue", "WARNING"):
            self.publisher.served(0, 1010, True, 1010)
            self.assertEqual(self.publisher.suggested(1060), STEP)
            self.publisher.served(0, 1070, True, 1070)
            self.assertEqual(self.publisher.suggested(1180), 0)

    def test_nobody_served(self):
        """The smallest step is suggested if the attempts were crowded out but none was served in the window."""
        with self.assertLogs("core.login_queue", "WARNING"):
            self.publisher.crowded_out(1010, 1010)
            self.assertEqual(self.publisher.suggested(1060), STEP)

    def test_end_of_a_flood(self):
        """The attempts that a flood left behind don't make the window after it a contended one."""
        with self.assertLogs("core.login_queue", "WARNING"):
            self.publisher.crowded_out(1059, 1059)
            self.publisher.served(0, 1059, True, 1061)
            self.publisher.crowded_out(1059, 1061)
            self.assertEqual(self.publisher.suggested(1061), STEP)
        self.assertEqual(self.publisher.suggested(1120), 0)
