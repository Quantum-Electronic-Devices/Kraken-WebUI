"""
Simulation of the sign-in under three attacks on the suggested effort, with the real queue and a simulated clock. Tor
describes these strategies for its own queue: https://spec.torproject.org/hspow-spec/analysis-discussion.html

A proof is only its effort, and solving it takes the effort divided by the hash rate. ``test_login_simulation.py``
checks the results. This command prints how long the user waits::

    DJANGO_DEBUG=true python -m core.tests.login_simulation
"""

import asyncio
import itertools
import math
import os
from dataclasses import dataclass
from statistics import median

import django

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()

from django.conf import settings

from core.login_puzzle import Proof, Seed, next_step
from core.login_queue import Busy, EffortPublisher, LoginQueue
from core.tests.login_helpers import run_simulated

SMALLEST = settings.LOGIN_SMALLEST_EFFORT
WINDOW = settings.LOGIN_EFFORT_WINDOW
BUDGET = settings.LOGIN_SOLVING_BUDGET
HASH_RATE = 500_000  # Of the user per second: a slower phone
ARRIVALS = 100
SEED = Seed(0.0)
NONCES = itertools.count()


def next_effort(last, suggested, smallest, affordable):
    """The bid of the browser after `last`, None to give up: nextEffort() of static/js/login/client.js."""
    effort = suggested
    while effort > smallest and effort > affordable / 4:
        effort //= 2
    effort = max(effort, smallest, 2 * last)
    return effort if effort <= affordable else None


def make_proof(effort):
    """Another proof of the effort."""
    return Proof(effort, SEED, next(NONCES).to_bytes(16)) if effort else Proof()


@dataclass
class Result:
    """What the user got."""

    is_served: bool = False
    time: float = 0.0  # Until the answer
    spent: float = 0.0  # Hashes
    bids: int = 0  # Different attempts
    attacker: int = 0  # The highest bid of the attacker until then
    settled: bool = False  # Whether the suggestion was 0 again two windows after the attack


class Simulation:
    """One user who arrives `arrival` seconds after the start of an attack."""

    def __init__(self, attack, arrival):
        self.queue = LoginQueue(
            1 / settings.LOGIN_RATE,
            settings.LOGIN_QUEUE_CAPACITY,
            settings.LOGIN_MAX_WAIT,
            EffortPublisher(WINDOW, SMALLEST),
        )
        self.attack = attack
        self.arrival = arrival
        self.highest_bid = SMALLEST
        self.tasks = set()

    @property
    def suggested(self):
        """The published suggestion."""
        return self.queue.publisher.suggested(asyncio.get_running_loop().time())

    async def send(self, proof):
        """Whether the attempt was served."""
        try:
            await self.queue.wait_turn(proof)
        except Busy:
            return False
        return True

    def bid(self, effort):
        """An attempt of the attacker, who does not wait for the answer."""
        self.highest_bid = max(self.highest_bid, effort)
        task = asyncio.create_task(self.send(make_proof(effort)))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def resend(self, proof):
        """Send a refused attempt again until it is served."""
        while True:
            await asyncio.sleep(settings.LOGIN_RESEND_PAUSE)
            if await self.send(proof):
                return

    async def sign_in(self, result):
        """The user: signIn() of static/js/login/client.js."""
        refused = None
        while True:
            suggested = self.suggested
            effort = 0
            if refused or suggested:
                affordable = HASH_RATE * BUDGET - result.spent
                effort = next_effort(refused.effort if refused else 0, suggested, SMALLEST, affordable)
            if effort is None:
                return
            solving = effort / HASH_RATE
            if refused:
                resending = asyncio.create_task(self.resend(refused))
                start = asyncio.get_running_loop().time()
                await asyncio.wait([resending], timeout=solving)
                result.spent += (asyncio.get_running_loop().time() - start) * HASH_RATE
                if resending.done():
                    result.is_served = True
                    return
                resending.cancel()
            else:
                await asyncio.sleep(solving)
                result.spent += effort
            result.bids += 1
            refused = make_proof(effort)
            if await self.send(refused):
                result.is_served = True
                return

    async def _run(self):
        loop = asyncio.get_running_loop()
        self.queue.publisher.suggested(loop.time())  # The first window starts with the attack
        attack = asyncio.create_task(self.attack(self))
        await asyncio.sleep(self.arrival)
        result = Result()
        await self.sign_in(result)
        result.time = loop.time() - self.arrival
        result.attacker = self.highest_bid
        if not attack.done():
            attack.cancel()
            end = loop.time()
        else:
            end = attack.result()
        # The attempts that wait are the rest of the attack
        await asyncio.sleep(max(0.0, end + 2 * WINDOW - loop.time()))
        result.settled = self.suggested == 0
        return result

    def run(self):
        """Simulate it."""
        return run_simulated(self._run())


def head_start(simulation, effort):
    """
    Three more bids at once. As many as are served arrive afterwards, so some always wait: nobody else is served without
    outbidding them, and the window counts as contended.
    """
    for _ in range(3):
        simulation.bid(effort)


async def steady_outbidder(simulation):
    """One bid per second, one step above the suggestion."""
    effort = 0
    while True:
        if effort != next_step(simulation.suggested, SMALLEST):
            effort = next_step(simulation.suggested, SMALLEST)
            head_start(simulation, effort)
        simulation.bid(effort)
        await asyncio.sleep(1)


def low_suggestion(effort):
    """A flood without proofs keeps the suggestion low, while one bid of the effort per second is served."""

    async def attack(simulation):
        while True:
            simulation.bid(effort)
            for _ in range(4):
                simulation.bid(0)
                await asyncio.sleep(0.25)

    return attack


async def inflated_suggestion(simulation):
    """One bid per second of all the user can afford, for a window. The user arrives in the next one."""
    effort = 2 ** int(math.log2(HASH_RATE * BUDGET))
    head_start(simulation, effort)
    for _ in range(math.ceil(WINDOW) - 3):
        simulation.bid(effort)
        await asyncio.sleep(1)
    return asyncio.get_running_loop().time()


# The attack, and the first arrival after its start
SCENARIOS = {
    "steady outbidder": (steady_outbidder, 0.0),
    # Every window raises the suggestion, and with it the bid of the attacker
    "the same, 2nd window": (steady_outbidder, WINDOW),
    "the same, 3rd window": (steady_outbidder, 2 * WINDOW),
    "the same, 4th window": (steady_outbidder, 3 * WINDOW),
    "the same, 5th window": (steady_outbidder, 4 * WINDOW),
    "low suggestion, 2^17": (low_suggestion(2**17), 0.0),
    "low suggestion, 2^20": (low_suggestion(2**20), 0.0),
    "low suggestion, 2^22": (low_suggestion(2**22), 0.0),
    "inflated suggestion": (inflated_suggestion, WINDOW),
}


def simulate(name):
    """The results of a scenario for users who arrive over one window."""
    attack, first = SCENARIOS[name]
    return [Simulation(attack, first + WINDOW * number / ARRIVALS).run() for number in range(ARRIVALS)]


def main():
    """Print the waiting times."""
    for name in SCENARIOS:
        results = simulate(name)
        times = [result.time for result in results]
        print(
            f"{name:22} served {sum(result.is_served for result in results):3} of {ARRIVALS}, "
            f"median {median(times):5.1f} s, worst {max(times):5.1f} s, "
            f"work at most {max(result.spent / result.attacker for result in results):4.2f} times the attacker's bid"
        )


if __name__ == "__main__":
    main()
