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



class ReceiptTransportTests(unittest.TestCase):
    def setUp(self):
        import base64
        import hashlib
        import io
        from unittest.mock import Mock
        import release_receipt_transport as transport
        self.transport = transport
        self.receipt, self.expected = ProductionReceiptTests().evidence()
        self.time = dict(started_at="2026-12-11T13:20:00Z", now="2026-12-11T13:30:00Z")
        self.raw = json.dumps(self.receipt, sort_keys=True, separators=(",", ":")).encode()
        self.checksum = base64.b64encode(hashlib.sha256(self.raw).digest()).decode()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.version = "opaque-version-1"
        self.client = Mock()
        self.client.put_object.return_value = {
            "VersionId": self.version, "ChecksumSHA256": self.checksum,
            "ServerSideEncryption": "AES256"}
        self.client.get_object.return_value = {
            "VersionId": self.version, "ChecksumSHA256": self.checksum,
            "ServerSideEncryption": "AES256", "ContentType": "application/json",
            "ContentLength": len(self.raw), "Body": io.BytesIO(self.raw)}

    def publish(self):
        return self.transport.publish(self.client, self.receipt, self.expected, **self.time)

    def read(self):
        return self.transport.read(self.client, self.expected, version_id=self.version,
                                   receipt_sha256=self.digest, **self.time)

    def test_conditional_write_and_versioned_read(self):
        tx = self.transport
        publication = self.publish()
        self.assertFalse(publication["deployment_verified"])
        self.assertEqual(publication["receipt_sha256"], self.digest)
        args = self.client.put_object.call_args.kwargs
        self.assertEqual(args, dict(Bucket=tx.BUCKET, Key=tx.receipt_key(self.expected["correlation_id"]),
            Body=self.raw, ExpectedBucketOwner=tx.ACCOUNT, ContentType="application/json",
            ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
            ChecksumSHA256=self.checksum, IfNoneMatch="*"))
        result = self.read()
        self.assertEqual(result["state"], "verifying")
        self.assertFalse(result["deployment_verified"])
        self.client.get_object.assert_called_once_with(
            Bucket=tx.BUCKET, Key=args["Key"], VersionId=self.version,
            ExpectedBucketOwner=tx.ACCOUNT, ChecksumMode="ENABLED")
        self.assertTrue(self.client.get_object.return_value["Body"].closed)

    def test_invalid_receipt_never_writes(self):
        self.receipt["observed_runtime_digest"] = "f"*64
        with self.assertRaises(ValueError):
            self.publish()
        self.client.put_object.assert_not_called()

    def test_lost_response_and_missing_version_never_retry(self):
        self.client.put_object.side_effect = TimeoutError("untrusted diagnostic")
        with self.assertRaisesRegex(ValueError, "^receipt-publication-reconciliation-required$"):
            self.publish()
        self.client.put_object.assert_called_once()
        self.client.get_object.assert_not_called()
        self.client.put_object.reset_mock(side_effect=True)
        self.client.put_object.return_value["VersionId"] = "null"
        with self.assertRaisesRegex(ValueError, "reconciliation-required"):
            self.publish()
        self.client.put_object.assert_called_once()

    def test_reject_drift_and_close_body(self):
        import io
        for key, value in (("VersionId", "other"), ("ChecksumSHA256", "wrong"),
                           ("ContentLength", 9000), ("ContentType", "text/plain"),
                           ("ServerSideEncryption", None), ("DeleteMarker", True),
                           ("Body", None)):
            with self.subTest(key=key):
                self.setUp()
                if key == "Body":
                    value = io.BytesIO(b"x"*len(self.raw))
                self.client.get_object.return_value[key] = value
                body = self.client.get_object.return_value["Body"]
                with self.assertRaises(ValueError):
                    self.read()
                self.assertTrue(body.closed)
        self.setUp()
        self.digest = "f"*64
        with self.assertRaises(ValueError):
            self.read()

    def test_exact_object_policies(self):
        tx = self.transport
        policies = tx.proposed_session_policies(self.expected["correlation_id"], self.version)
        publisher = policies["publisher"]["Statement"][0]
        reader = policies["reader"]["Statement"][0]
        self.assertEqual(publisher["Action"], "s3:PutObject")
        self.assertEqual(reader["Action"], "s3:GetObjectVersion")
        self.assertEqual(publisher["Resource"], reader["Resource"])
        self.assertNotIn("*", publisher["Resource"])
        self.assertEqual(publisher["Condition"]["StringEquals"]["s3:if-none-match"], "*")
        self.assertEqual(reader["Condition"]["StringEquals"]["s3:VersionId"], self.version)
        for invalid in ("", "../other", "a"*63, "A"*64):
            with self.assertRaises(ValueError):
                tx.receipt_key(invalid)
        with self.assertRaises(ValueError):
            tx.proposed_session_policies(self.expected["correlation_id"], "null")


if __name__ == "__main__":
    unittest.main()
