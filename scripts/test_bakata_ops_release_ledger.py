import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import release_ledger as ledger  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
CID = "c" * 64


def entry(state="requested", **overrides):
    row = {"schema": ledger.SCHEMA, "correlation_id": CID, "sha": SHA,
           "target": "production", "state": state, "verified": False,
           "created": "2026-12-09T17:00:00+00:00"}
    row.update(overrides)
    return row


class LedgerTests(unittest.TestCase):
    def test_append_roundtrip_and_idempotency(self):
        text = ledger.append("", entry())
        self.assertEqual(ledger.parse(text)[0]["state"], "requested")
        self.assertEqual(ledger.append(text, entry()), text)
        text = ledger.append(text, entry("validated"))
        text = ledger.append(text, entry("dispatched", run_id=7, run_attempt=1))
        self.assertEqual(ledger.state(ledger.parse(text), CID), "dispatched")

    def test_state_machine_is_closed(self):
        text = ledger.append("", entry())
        with self.assertRaisesRegex(ValueError, "invalid-transition"):
            ledger.append(text, entry("succeeded", verified=True))
        with self.assertRaisesRegex(ValueError, "invalid-transition"):
            ledger.append(text, entry("running"))
        with self.assertRaisesRegex(ValueError, "request-must-start"):
            ledger.append("", entry("validated"))

    def test_request_identity_cannot_change(self):
        text = ledger.append("", entry())
        with self.assertRaisesRegex(ValueError, "conflicting-request"):
            ledger.append(text, entry("validated", sha=OTHER))
        with self.assertRaisesRegex(ValueError, "conflicting-request"):
            ledger.append(text, entry("validated", target="qa"))

    def test_verified_only_on_success(self):
        with self.assertRaises(ValueError):
            ledger.validate(entry("verifying", verified=True))
        self.assertTrue(ledger.validate(entry("succeeded", verified=True))["verified"])

    def test_free_text_and_secrets_are_rejected(self):
        for note in ("token ghp_secret", "UPPER", "x" * 41):
            with self.assertRaises(ValueError):
                ledger.validate(entry(note=note))
        self.assertEqual(ledger.validate(entry(note="backup-verified"))["note"], "backup-verified")
        with self.assertRaises(ValueError):
            ledger.validate(dict(entry(), token="secret"))  # dropped, not stored

    def test_parse_bounds_and_tampering(self):
        with self.assertRaises(ValueError):
            ledger.parse("{not json}")
        with self.assertRaises(ValueError):
            ledger.parse(" " * (ledger.MAX_LINE + 1))
        with self.assertRaises(ValueError):
            ledger.parse("\n".join([ledger.serialize(entry())] * (ledger.MAX_ENTRIES + 1)))
        self.assertEqual(len(ledger.parse(ledger.serialize(entry()))), 1)

    def test_rollback_and_summary(self):
        rows = [entry("requested"),
                entry("validated"),
                entry("dispatched"),
                entry("running"),
                entry("verifying"),
                entry("succeeded", verified=True)]
        self.assertEqual(ledger.rollback_target(rows, "production", "d" * 40), SHA)
        self.assertIsNone(ledger.rollback_target(rows, "production", SHA))
        self.assertIsNone(ledger.rollback_target(rows, "qa", SHA))
        result = ledger.summary(rows)
        self.assertEqual(result["targets"]["production"]["state"], "succeeded")
        self.assertIsNone(result["targets"]["qa"])
        self.assertEqual(result["counts"]["succeeded"], 1)


if __name__ == "__main__":
    unittest.main()
