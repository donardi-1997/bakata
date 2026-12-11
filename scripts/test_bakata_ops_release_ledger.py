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



class ProductionReceiptTests(unittest.TestCase):
    def evidence(self):
        import hashlib
        binding = {"sha": SHA, "target": "production", "ci_run": 5,
                   "ci_attempt": 2, "artifact_id": 9}
        cid = hashlib.sha256(json.dumps(binding, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()
        binding.update(correlation_id=cid, github_digest="sha256:" + "d"*64,
                       runtime_digest="e"*64, run_id=71, run_attempt=1,
                       command_id="12345678-1234-1234-1234-123456789abc",
                       managed_node=ledger.PROD_NODE, document=ledger.PROD_DOCUMENT,
                       document_version="1")
        receipt = dict(binding, schema=ledger.PROD_RECEIPT_SCHEMA, state="succeeded",
                       observed_at="2026-12-11T13:25:00Z",
                       backup_receipt_sha256="1"*64, restore_receipt_sha256="2"*64,
                       previous_runtime_digest="3"*64, observed_runtime_digest="e"*64,
                       checks=dict.fromkeys(ledger.PROD_CHECKS, "pass"),
                       commercial_recovery_verified=False)
        return receipt, binding

    def match(self, receipt, binding):
        return ledger.match_production_receipt(receipt, binding,
                    started_at="2026-12-11T13:20:00Z", now="2026-12-11T13:30:00Z")

    def test_exact_receipt_is_not_authority(self):
        receipt, binding = self.evidence()
        result = self.match(receipt, binding)
        self.assertTrue(result["contract_matched"])
        self.assertFalse(result["deployment_verified"])
        self.assertEqual(result["state"], "verifying")
        self.assertEqual(len(result["receipt_sha256"]), 64)

    def test_reject_mismatched_and_incomplete_evidence(self):
        for key, value in (("sha", OTHER), ("correlation_id", CID), ("ci_run", True),
                           ("run_id", 72), ("run_attempt", 2), ("artifact_id", 8),
                           ("command_id", "wrong"), ("github_digest", "sha256:"+"f"*64),
                           ("managed_node", "mi-other"), ("document_version", "$LATEST"),
                           ("observed_runtime_digest", "f"*64),
                           ("backup_receipt_sha256", None),
                           ("restore_receipt_sha256", None),
                           ("commercial_recovery_verified", True),
                           ("state", "rolled-back"),
                           ("observed_at", "2026-12-11T13:19:59Z"),
                           ("observed_at", "2026-12-11T13:30:01Z"),
                           ("observed_at", "2026-12-11T13:25:00")):
            with self.subTest(key=key, value=value):
                receipt, binding = self.evidence()
                receipt[key] = value
                with self.assertRaises(ValueError):
                    self.match(receipt, binding)
        receipt, binding = self.evidence()
        del receipt["checks"]["woocommerce"]
        with self.assertRaises(ValueError):
            self.match(receipt, binding)
        receipt, binding = self.evidence()
        receipt["checks"]["mariadb"] = "fail"
        with self.assertRaises(ValueError):
            self.match(receipt, binding)
        receipt, binding = self.evidence()
        receipt["raw_log"] = "not admitted"
        with self.assertRaises(ValueError):
            self.match(receipt, binding)

    def test_agreeing_but_wrong_target_or_correlation_is_rejected(self):
        for key, value in (("target", "qa"), ("managed_node", "mi-other"),
                           ("document", "AWS-RunShellScript"),
                           ("document_version", "$LATEST"), ("correlation_id", CID)):
            receipt, binding = self.evidence()
            receipt[key] = binding[key] = value
            with self.assertRaises(ValueError):
                self.match(receipt, binding)

    def test_legacy_cli_success_and_green_ci_are_not_receipts(self):
        _, binding = self.evidence()
        for row in ({"schema": "bakata-prod-release-cli-v1", "state": "succeeded",
                     "verified": True, "sha": SHA},
                    {"conclusion": "success", "head_sha": SHA}):
            with self.assertRaises(ValueError):
                self.match(row, binding)


if __name__ == "__main__":
    unittest.main()
