"""Offline test of the GA-10 rehearsal driver (POSIX only: real flock/fsync)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ga10_rehearsal as ga10  # noqa: E402


@unittest.skipUnless(os.name == "posix", "needs POSIX flock/fsync (run under WSL)")
class RehearsalTests(unittest.TestCase):
    def rehearse(self):
        masked = {"is_active": "inactive", "is_enabled": "masked"}
        base = Path(tempfile.mkdtemp()) / "base"
        with ga10.no_network():
            return base, ga10.run(base, ssm_state=lambda: dict(masked))

    def test_full_cycle_evidence(self):
        base, evidence = self.rehearse()
        names = [row["step"] for row in evidence["steps"]]
        self.assertEqual(names, [
            "baseline", "recover-clean-journal", "install-B",
            "interrupted-state-blocks-new-install", "recover-interrupted",
            "rollback-to-A"])
        by = {row["step"]: row for row in evidence["steps"]}
        release_a = by["baseline"]["current"]
        self.assertTrue(release_a.endswith(
            ga10.SHA_A + "-" + __import__("hashlib").sha256(b"A").hexdigest()))
        self.assertTrue(by["install-B"]["current"].split("/")[-1]
                        .startswith(ga10.SHA_B))
        self.assertEqual(by["recover-interrupted"]["result"]["state"],
                         "rolled-back")
        self.assertFalse(by["recover-interrupted"]["marker_exists"])
        self.assertEqual(by["rollback-to-A"]["current"], release_a)
        self.assertEqual(by["interrupted-state-blocks-new-install"]["result"],
                         {"state": "blocked", "reason": "reconciliation-required"})
        for row in evidence["steps"]:
            self.assertEqual(row["ssm"], {"is_active": "inactive",
                                          "is_enabled": "masked"})
        self.assertEqual(evidence["final_journal_state"], "succeeded")
        self.assertEqual(evidence["activation"], "active")
        self.assertFalse(evidence["marker_present"])
        self.assertEqual([r["state"] for r in evidence["ledger_rows"]],
                         ["succeeded", "succeeded"])
        self.assertEqual(
            {r["verification_scope"] for r in evidence["ledger_rows"]},
            {"runtime-callback"})
        self.assertEqual(len(evidence["runtime_applied"]), 3)
        json.dumps(evidence)

    def test_existing_base_is_refused_and_network_is_blocked(self):
        base = Path(tempfile.mkdtemp())
        with self.assertRaises(SystemExit):
            ga10.build_fixture(base, __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc))
        import socket
        with ga10.no_network():
            with self.assertRaises(OSError):
                socket.socket()


if __name__ == "__main__":
    unittest.main()
