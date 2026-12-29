"""
The sign-in passes the simulated attacks on the suggested effort (core.tests.login_simulation). The simulation is
optional, it runs with ``LOGIN_SIMULATION=true``.
"""

import json
import logging
import os
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.test import SimpleTestCase

from core.tests.login_simulation import HASH_RATE, SCENARIOS, next_effort, simulate


class ClientRuleTests(SimpleTestCase):
    """The simulated user."""

    def test_client_rule(self):
        """The simulated user bids like the browser, see login_client.test.js for the same cases."""
        for case in json.loads(Path(__file__).with_name("login_efforts.json").read_text("utf-8")):
            with self.subTest(case):
                expected = case.pop("next")
                self.assertEqual(next_effort(**case), expected)


@skipUnless(os.environ.get("LOGIN_SIMULATION") == "true", "optional, runs with LOGIN_SIMULATION=true")
class SimulationTests(SimpleTestCase):
    """A slow phone signs in although an attacker outbids it, or drives the suggested effort down or up."""

    def setUp(self):
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_outbid(self):
        """
        The user is served within a window and two longest waits, for at most four times the effort of the attacker.
        Afterwards, the suggestion is 0 again within two windows.
        """
        longest = settings.LOGIN_EFFORT_WINDOW + 2 * settings.LOGIN_MAX_WAIT
        for name in SCENARIOS:
            if name == "inflated suggestion":
                continue
            for number, result in enumerate(simulate(name)):
                with self.subTest(name, arrival=number):
                    self.assertTrue(result.is_served)
                    self.assertLessEqual(result.time, longest)
                    self.assertLessEqual(result.spent, 4 * result.attacker)
                    self.assertTrue(result.settled)

    def test_inflated_suggestion(self):
        """After the attacker has driven the suggestion up, the first bid is served, for a quarter of the budget."""
        for number, result in enumerate(simulate("inflated suggestion")):
            with self.subTest(arrival=number):
                self.assertTrue(result.is_served)
                self.assertEqual(result.bids, 1)
                self.assertGreater(result.spent, 0)  # Otherwise nothing was suggested
                self.assertLessEqual(result.spent, HASH_RATE * settings.LOGIN_SOLVING_BUDGET / 4)
                self.assertTrue(result.settled)
