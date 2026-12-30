"""Tests of the puzzles of the sign-in (core.login_puzzle)."""

import hashlib
import json
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from core.hashwx import HASHWX, MODULE
from core.login_puzzle import InvalidProof, LoginPuzzle, is_step, next_step
from core.tests.login_helpers import solve


class HashWXTests(SimpleTestCase):
    """The hash function."""

    def test_pinned_file(self):
        """hashwx.wasm is the file that .hashwx_version pins, which scripts/update-hashwx.sh builds from the source."""
        pin = (settings.BASE_DIR / ".hashwx_version").read_text("utf-8")
        self.assertIn(f"wasm_sha256={hashlib.sha256(MODULE.read_bytes()).hexdigest()}\n", pin)

    def test_vectors(self):
        """The test vectors of the specification of HashWX, and a nonce that is negative as a signed number."""
        first = b"This is a test seed for hashwx\0\0"
        second = b"Lorem ipsum dolor sit amet".ljust(32, b"\0")
        for seed, nonce, expected in (
            (first, 0, 0x973684176F8EE362),
            (first, 123456, 0x401983BB07D69B07),
            (second, 123456, 0x4AF38D834A9A8D3D),
            (second, 987654321123456789, 0x6A8A5514432E17A3),
        ):
            with self.subTest(seed=seed, nonce=nonce):
                self.assertEqual(HASHWX.hash(seed, nonce), expected)
        self.assertNotEqual(HASHWX.hash(first, 2**64 - 1), HASHWX.hash(first, 0))


class EffortTests(SimpleTestCase):
    """The steps of the effort."""

    def test_steps(self):
        """The steps are the smallest one times a power of two."""
        self.assertEqual([effort for effort in range(-8, 70) if is_step(effort, 8)], [8, 16, 32, 64])
        self.assertEqual([next_step(effort, 8) for effort in (0, 7, 8, 9, 16)], [8, 8, 16, 16, 32])


class LoginPuzzleTests(SimpleTestCase):
    """Which proofs are accepted."""

    def setUp(self):
        self.puzzle = LoginPuzzle(smallest_effort=4, seed_lifetime=600)

    def proof(self, now=0.0, **kwargs):
        """A proof of alice for the seed at the time `now`."""
        return solve(self.puzzle.seed(now).value.hex(), "alice", 16, **kwargs)

    def assert_invalid(self, proof, now=0.0, username="alice"):
        """The proof is refused."""
        with self.assertRaises(InvalidProof):
            self.puzzle.check(username, proof, now)

    def assert_valid(self, proof, now=0.0):
        """The proof is accepted for alice."""
        self.assertEqual(self.puzzle.check("alice", proof, now).effort, 16)

    def test_no_proof(self):
        """An attempt without a proof has the effort 0."""
        self.assertEqual(self.puzzle.check("alice", {}, 0).effort, 0)
        self.assertEqual(self.puzzle.check("alice", {"effort": "0"}, 0).effort, 0)

    def test_same_proof(self):
        """Another spelling or a smaller claimed effort does not make another proof, another nonce does."""
        fields = self.proof(nonce=b"\xab" * 16)
        proof = self.puzzle.check("alice", fields, 0)
        for change in ({}, {"nonce": fields["nonce"].upper()}, {"effort": "8"}):
            self.assertEqual(self.puzzle.check("alice", fields | change, 0), proof)
        self.assertNotEqual(self.puzzle.check("alice", self.proof(nonce=b"\xac" * 16), 0), proof)

    def test_effort_not_met(self):
        """A proof that claims more than its hash meets, or that was made for another user, is refused."""
        proof = self.proof()
        self.assert_invalid(proof | {"effort": str(2**60)})
        # At another user, the proof meets a high effort only by chance
        self.assert_invalid(proof | {"effort": str(2**60)}, username="bob")
        self.assert_valid(proof)

    def test_malformed(self):
        """Missing and malformed fields are refused."""
        proof = self.proof()
        for name in ("seed", "nonce", "counter"):
            with self.subTest(missing=name):
                self.assert_invalid({key: value for key, value in proof.items() if key != name})
        for change in (
            {"effort": "x"},
            {"effort": "-4"},
            {"effort": "12"},  # No step
            {"effort": "2"},  # Below the smallest one
            {"seed": "xy"},
            {"nonce": "ab"},
            {"counter": "-1"},
            {"counter": str(2**64)},
        ):
            with self.subTest(change):
                self.assert_invalid(proof | change)

    def test_seed_lifetime(self):
        """The seed is replaced after its lifetime; the previous one stays valid, an older one does not."""
        proof = self.proof()
        self.assertEqual(self.puzzle.seed(599).value.hex(), proof["seed"])
        self.assertNotEqual(self.puzzle.seed(1100).value.hex(), proof["seed"])
        self.assert_valid(proof, 1199)
        self.assert_invalid(proof, 1200)

    def test_unused_for_long(self):
        """A seed that nobody asked to replace in time is not valid any longer than usual."""
        proof = self.proof()
        self.assert_invalid(proof, 1200)
        self.assertNotEqual(self.puzzle.seed(1200).value.hex(), proof["seed"])


class BrowserProofTests(SimpleTestCase):
    """The proof that the solver of the browser finds is valid on the server."""

    def test_browser_proof(self):
        """The proof was found by static/js/login/, see login_solver_pool.test.js."""
        fixture = json.loads((settings.BASE_DIR / "core/tests/login_proof.json").read_text("utf-8"))
        puzzle = LoginPuzzle(smallest_effort=fixture["effort"], seed_lifetime=600)
        with mock.patch("secrets.token_bytes", return_value=bytes.fromhex(fixture["seed"])):
            puzzle.seed(0)
        fields = {name: str(value) for name, value in fixture.items()}
        self.assertEqual(puzzle.check(fixture["username"], fields, 0).effort, fixture["effort"])
        with self.assertRaises(InvalidProof):
            puzzle.check(fixture["username"], fields | {"counter": str(fixture["counter"] - 1)}, 0)
