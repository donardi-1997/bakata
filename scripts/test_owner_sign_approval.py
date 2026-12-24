#!/usr/bin/env python3
"""The owner signing helper emits rows the pinned consumer accepts."""
import base64
import datetime as dt
import hashlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import owner_sign_approval as sign  # noqa: E402
import release_dual_approval as dual  # noqa: E402

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
except Exception:  # pragma: no cover
    Ed25519PrivateKey = None


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class SignApprovalTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.fingerprint = hashlib.sha256(raw).hexdigest()
        self.key_id = "owner-authorization-1-" + self.fingerprint[:12]
        self.pins = {"owner": {self.key_id: {
            "public_key_b64": base64.b64encode(raw).decode("ascii"),
            "fingerprint": self.fingerprint, "revoked": False,
            "valid_from": "2026-01-01T00:00:00+00:00",
            "valid_until": "2027-01-01T00:00:00+00:00"}}}
        self.signed_at = dt.datetime.now(dt.timezone.utc).isoformat()

    def _row(self, payload):
        return sign.build_row(payload=payload, role="owner",
                              purpose="test-act-owner", private=self.key,
                              key_id=self.key_id,
                              signer_id="00000000-0000-4000-8000-000000000001",
                              signed_at=self.signed_at)

    def test_row_verifies_against_the_pinned_owner_key(self):
        payload = {"act": "A12-4", "n": 1}
        row = self._row(payload)
        self.assertFalse(row["execution_authorized"])
        verified = dual.verify_one(
            row, role="owner", purpose="test-act-owner",
            expected_payload_sha256=dual.payload_sha256(payload),
            pinned_keys=self.pins, now=dt.datetime.now(dt.timezone.utc))
        self.assertEqual(verified["fingerprint"], self.fingerprint)

    def test_a_different_payload_is_rejected(self):
        row = self._row({"n": 1})
        with self.assertRaises(dual.ApprovalBlocked):
            dual.verify_one(row, role="owner", purpose="test-act-owner",
                            expected_payload_sha256=dual.payload_sha256(
                                {"n": 2}),
                            pinned_keys=self.pins)

    def test_a_reused_identity_cannot_pass_as_verifier(self):
        row = self._row({"n": 1})
        with self.assertRaises(dual.ApprovalBlocked):
            dual.verify_one(row, role="verifier", purpose="test-act-owner",
                            expected_payload_sha256=dual.payload_sha256(
                                {"n": 1}),
                            pinned_keys=self.pins)


if __name__ == "__main__":
    unittest.main()
