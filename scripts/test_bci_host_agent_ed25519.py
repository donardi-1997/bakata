"""Offline tests for the Host Agent Ed25519 act/anchor verifier.

Fixture keys are generated in memory per test run and never leave the
process.  No AWS, network, host, real key or service activation.
"""
import base64
import hashlib
import json
from functools import lru_cache
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_owner_approval as owner_approval  # noqa: E402
import host_agent_slot as slot  # noqa: E402

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
except ImportError:  # pragma: no cover - CI fixture has the dependency
    Ed25519PrivateKey = None


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def key_id(purpose, private, generation=1):
    raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return "%s-%d-%s" % (purpose, generation, hashlib.sha256(raw).hexdigest()[:12])


def public_b64(private):
    return b64(private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def registry(entries, updated_at=1000):
    return envelope.canonical({"schema": ed.REGISTRY_SCHEMA,
                               "updated_at": updated_at, "keys": entries})


def entry(purpose, private, *, not_before=100, not_after=10000, revoked_at=None,
          generation=1):
    return {"key_id": key_id(purpose, private, generation), "purpose": purpose,
            "public_key": public_b64(private), "not_before": not_before,
            "not_after": not_after, "revoked_at": revoked_at}


def act(purpose, private, payload, *, signed_at=500, sequence=1, alg="ed25519",
        sign=True, kid=None):
    row = {"schema": ed.ACT_SCHEMA, "purpose": purpose,
           "key_id": kid or key_id(purpose, private), "alg": alg,
           "signed_at": signed_at, "sequence": sequence, "payload": payload}
    if sign:
        row["signature_ed25519"] = b64(private.sign(ed.signing_message(row)))
    else:
        row["signature_ed25519"] = b64(b"\x00" * 64)
    return envelope.canonical(row)


@lru_cache
def owner_fixture_key():
    return Ed25519PrivateKey.generate()


def owner_fixture_registry():
    return registry([entry(owner_approval.PURPOSE, owner_fixture_key(),
                           not_before=0, not_after=4102444800)])


def signed_approval(operation, approval, *, private=None, kid=None,
                    install_pins=None):
    if private is None:
        private = owner_fixture_key()
    destination = "s3://" + slot.BUCKET + "/" + slot.approval_key(
        operation["host_id"], operation["operation_id"])
    payload = owner_approval.payload_for(
        approval, operation, destination, install_pins=install_pins)
    signed_at = int(envelope._stamp(approval["approved_at"]).timestamp())
    return {"schema": owner_approval.SCHEMA, "approval": approval,
            "owner_act": json.loads(act(
                owner_approval.PURPOSE, private, payload, signed_at=signed_at,
                sequence=operation["sequence"], kid=kid))}


def owner_payload(**overrides):
    payload = {"operation_id": "a" * 64, "type": "recover",
               "parameters_sha256": "b" * 64, "host_id": "host-a1",
               "host_epoch": 1, "sequence": 1, "not_before": 100,
               "claim_before": 10000, "destination": "s3://evidence/ops/"}
    payload.update(overrides)
    return payload


def verifier_payload():
    return {"correlation_id": "gen15-review", "evidence_sha256": "c" * 64,
            "interval_start": 100, "interval_end": 200,
            "results": {"p1": "PASS", "p2": "FAIL"},
            "verifier_identity": "A3", "execution_authorized": False}


def host_payload():
    return {"operation_id": "d" * 64, "nonce": "e" * 64, "host_id": "host-a1",
            "host_epoch": 1, "sequence": 1, "slot_version_id": "slot-v1",
            "slot_sha256": "f" * 64, "claim_version_id": "claim-v1",
            "claim_sha256": "1" * 64, "approval_version_id": "approval-v1",
            "approval_sha256": "2" * 64, "state": "idle", "reason": "ok",
            "observed_at": 500}


def anchor(private, key, ledger_seq, entry_sha, keys_sha, anchored_at, prev):
    row = {"schema": ed.ANCHOR_SCHEMA, "ledger_seq": ledger_seq,
           "entry_sha256": entry_sha, "keys_sha256": keys_sha,
           "anchored_at": anchored_at, "prev_anchor_sha256": prev,
           "key_id": key, "alg": "ed25519"}
    row["signature_ed25519"] = b64(private.sign(ed.anchor_signing_message(row)))
    return envelope.canonical(row)


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class Ed25519Tests(unittest.TestCase):
    def setUp(self):
        self.owner = Ed25519PrivateKey.generate()
        self.verifier = Ed25519PrivateKey.generate()
        self.host = Ed25519PrivateKey.generate()
        self.other = Ed25519PrivateKey.generate()
        self.entries = [entry("owner-authorization", self.owner),
                        entry("verifier-attestation", self.verifier),
                        entry("host-identity", self.host)]
        self.registry = registry(self.entries)
        self.registry_sha = hashlib.sha256(self.registry).hexdigest()
        self.owner_id = key_id("owner-authorization", self.owner)

    def verify(self, raw, reg, **kw):
        kw.setdefault("now", 1000)
        return ed.verify_act(raw, reg, **kw)

    def verify_anchor(self, raw, reg, **kw):
        kw.setdefault("now", 10000)
        kw.setdefault("max_age", 10000)
        return ed.verify_anchor(raw, reg, **kw)

    def test_owner_act_valid(self):
        self.assertEqual(self.verify(act("owner-authorization", self.owner,
                                           owner_payload()), self.registry),
                         {self.owner_id: 1})

    def test_verifier_act_valid(self):
        result = self.verify(act("verifier-attestation", self.verifier,
                                   verifier_payload()), self.registry)
        self.assertIn(key_id("verifier-attestation", self.verifier), result)

    def test_host_identity_act_valid(self):
        result = self.verify(act("host-identity", self.host, host_payload()),
                               self.registry)
        self.assertIn(key_id("host-identity", self.host), result)

    def test_wrong_purpose_key_rejected(self):
        with self.assertRaisesRegex(ed.Invalid, "key-purpose-mismatch"):
            self.verify(act("owner-authorization", self.verifier,
                              owner_payload(),
                              kid=key_id("verifier-attestation", self.verifier)),
                          self.registry)

    def test_tampered_payload_rejected(self):
        raw = act("owner-authorization", self.owner, owner_payload())
        row = json.loads(raw)
        row["payload"]["host_epoch"] = 2
        with self.assertRaisesRegex(ed.Invalid, "invalid-signature"):
            self.verify(envelope.canonical(row), self.registry)

    def test_extra_payload_field_rejected(self):
        payload = owner_payload()
        payload["extra"] = 1
        with self.assertRaisesRegex(ed.Invalid, "invalid-payload-fields"):
            self.verify(act("owner-authorization", self.owner, payload),
                          self.registry)

    def test_wrong_alg_rejected(self):
        with self.assertRaisesRegex(ed.Invalid, "unsupported-alg"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload(), alg="rsa"), self.registry)

    def test_malformed_signature_rejected(self):
        raw = act("owner-authorization", self.owner, owner_payload())
        row = json.loads(raw)
        row["signature_ed25519"] = "!!!"
        with self.assertRaisesRegex(ed.Invalid, "invalid-signature"):
            self.verify(envelope.canonical(row), self.registry)

    def test_expired_key_rejected(self):
        reg = registry([entry("owner-authorization", self.owner,
                              not_after=400)])
        with self.assertRaisesRegex(ed.Invalid, "key-not-valid"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload(), signed_at=500), reg)

    def test_not_yet_valid_key_rejected(self):
        reg = registry([entry("owner-authorization", self.owner,
                              not_before=600)])
        with self.assertRaisesRegex(ed.Invalid, "key-not-valid"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload(), signed_at=500), reg)

    def test_revoked_key_rejected(self):
        reg = registry([entry("owner-authorization", self.owner,
                              revoked_at=450)])
        with self.assertRaisesRegex(ed.Invalid, "key-revoked"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload(), signed_at=500), reg)

    def test_historical_signature_before_revocation_accepted(self):
        reg = registry([entry("owner-authorization", self.owner,
                              revoked_at=600)])
        result = self.verify(act("owner-authorization", self.owner,
                                   owner_payload(), signed_at=500), reg)
        self.assertIn(self.owner_id, result)

    def test_sequence_replay_rejected(self):
        raw = act("owner-authorization", self.owner, owner_payload(sequence=2), sequence=2)
        with self.assertRaisesRegex(ed.Invalid, "sequence-replay"):
            self.verify(raw, self.registry, watermark={self.owner_id: 2})

    def test_sequence_advances_watermark(self):
        raw = act("owner-authorization", self.owner, owner_payload(sequence=3), sequence=3)
        updated = self.verify(raw, self.registry, watermark={self.owner_id: 2})
        self.assertEqual(updated[self.owner_id], 3)

    def test_future_signed_at_rejected_with_clock(self):
        with self.assertRaisesRegex(ed.Invalid, "signed-at-in-future"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload(), signed_at=2000),
                          self.registry, now=1000)

    def test_noncanonical_registry_rejected(self):
        raw = b" " + self.registry
        with self.assertRaisesRegex(ed.Invalid, "noncanonical-registry"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload()), raw)

    def test_registry_unknown_field_rejected(self):
        row = json.loads(self.registry)
        row["extra"] = 0
        with self.assertRaisesRegex(ed.Invalid, "invalid-registry-fields"):
            self.verify(act("owner-authorization", self.owner,
                              owner_payload()), envelope.canonical(row))

    def test_key_id_must_match_public_key(self):
        bad = dict(self.entries[0])
        bad["key_id"] = "owner-authorization-1-000000000000"
        with self.assertRaisesRegex(ed.Invalid, "key-id-does-not-match"):
            ed.Registry.from_document(registry([bad]))

    def test_attestation_cannot_authorize_execution(self):
        payload = verifier_payload()
        payload["execution_authorized"] = True
        with self.assertRaisesRegex(ed.Invalid, "cannot-authorize"):
            self.verify(act("verifier-attestation", self.verifier, payload),
                          self.registry)

    def test_install_payload_optional_fields(self):
        payload = owner_payload(type="install",
                                install={"latch_generation": 1,
                                         "latch_nonce": "3" * 64,
                                         "reserve_pins": ["4" * 64]})
        result = self.verify(act("owner-authorization", self.owner, payload),
                               self.registry)
        self.assertIn(self.owner_id, result)

    def test_install_fields_require_install_type(self):
        payload = owner_payload(install={"latch_generation": 1,
                                         "latch_nonce": "3" * 64,
                                         "reserve_pins": ["4" * 64]})
        with self.assertRaisesRegex(ed.Invalid, "invalid-install"):
            self.verify(act("owner-authorization", self.owner, payload),
                          self.registry)

    def test_anchor_genesis_valid(self):
        raw = anchor(self.owner, self.owner_id, 1, "5" * 64, self.registry_sha, 100, ed.GENESIS)
        result = self.verify_anchor(raw, self.registry, now=110, max_age=60)
        self.assertEqual(result["ledger_seq"], 1)

    def test_anchor_chain_valid(self):
        first = anchor(self.owner, self.owner_id, 1, "5" * 64, "6" * 64, 100, ed.GENESIS)
        second = anchor(self.owner, self.owner_id, 2, "7" * 64, self.registry_sha, 200,
                        hashlib.sha256(first).hexdigest())
        self.verify_anchor(second, self.registry, previous_raw=first,
                         now=210, max_age=60)

    def test_anchor_prev_mismatch_rejected(self):
        first = anchor(self.owner, self.owner_id, 1, "5" * 64, "6" * 64, 100, ed.GENESIS)
        second = anchor(self.owner, self.owner_id, 2, "7" * 64, self.registry_sha, 200, "9" * 64)
        with self.assertRaisesRegex(ed.Invalid, "anchor-prev-mismatch"):
            self.verify_anchor(second, self.registry, previous_raw=first)

    def test_anchor_ledger_rollback_rejected(self):
        first = anchor(self.owner, self.owner_id, 2, "5" * 64, "6" * 64, 100, ed.GENESIS)
        second = anchor(self.owner, self.owner_id, 1, "7" * 64, self.registry_sha, 200,
                        hashlib.sha256(first).hexdigest())
        with self.assertRaisesRegex(ed.Invalid, "anchor-ledger-rollback"):
            self.verify_anchor(second, self.registry, previous_raw=first)

    def test_anchor_stale_rejected(self):
        raw = anchor(self.owner, self.owner_id, 1, "5" * 64, self.registry_sha, 100, ed.GENESIS)
        with self.assertRaisesRegex(ed.Invalid, "anchor-stale"):
            self.verify_anchor(raw, self.registry, now=1000, max_age=60)

    def test_anchor_from_future_rejected(self):
        raw = anchor(self.owner, self.owner_id, 1, "5" * 64, self.registry_sha, 2000, ed.GENESIS)
        with self.assertRaisesRegex(ed.Invalid, "anchor-from-future"):
            self.verify_anchor(raw, self.registry, now=1000)

    def test_anchor_registry_rollback_rejected(self):
        raw = anchor(self.owner, self.owner_id, 1, "5" * 64, self.registry_sha, 100, ed.GENESIS)
        with self.assertRaisesRegex(ed.Invalid, "registry-rollback"):
            self.verify_anchor(raw, self.registry, updated_at_floor=2000)


    def test_registry_accepts_rotated_generation(self):
        reg = registry([entry("owner-authorization", self.owner, generation=1),
                        entry("owner-authorization", self.other, generation=2)])
        raw = act("owner-authorization", self.other, owner_payload(),
                  kid=key_id("owner-authorization", self.other, 2))
        self.assertIn(key_id("owner-authorization", self.other, 2),
                      self.verify(raw, reg))

    def test_registry_rejects_fingerprint_mismatch(self):
        bad = dict(self.entries[0])
        bad["key_id"] = bad["key_id"][:-12] + "0" * 12
        with self.assertRaisesRegex(ed.Invalid, "key-id-does-not-match"):
            ed.Registry.from_document(registry([bad]))

    def test_sequence_mismatch_between_act_and_payload(self):
        payload = owner_payload(sequence=2)
        with self.assertRaisesRegex(ed.Invalid, "sequence-mismatch"):
            self.verify(act("owner-authorization", self.owner, payload,
                              sequence=1), self.registry)

    def test_owner_signed_at_outside_claim_window(self):
        payload = owner_payload(not_before=600, claim_before=700)
        with self.assertRaisesRegex(ed.Invalid, "signed-at-outside"):
            self.verify(act("owner-authorization", self.owner, payload,
                              signed_at=500), self.registry)

    def test_anchor_chain_full_verification(self):
        first = anchor(self.owner, self.owner_id, 1, "5" * 64, "6" * 64, 100, ed.GENESIS)
        second = anchor(self.owner, self.owner_id, 2, "7" * 64, "8" * 64, 200,
                        hashlib.sha256(first).hexdigest())
        third = anchor(self.owner, self.owner_id, 3, "9" * 64,
                       hashlib.sha256(self.registry).hexdigest(), 300,
                       hashlib.sha256(second).hexdigest())
        head = ed.verify_anchor_chain([first, second, third], self.registry,
                                      now=310, max_age=1000)
        self.assertEqual(head["ledger_seq"], 3)

    def test_anchor_chain_broken_link_rejected(self):
        first = anchor(self.owner, self.owner_id, 1, "5" * 64, "6" * 64, 100, ed.GENESIS)
        second = anchor(self.owner, self.owner_id, 2, "7" * 64,
                       hashlib.sha256(self.registry).hexdigest(), 200, "b" * 64)
        with self.assertRaisesRegex(ed.Invalid, "anchor-prev-mismatch"):
            ed.verify_anchor_chain([first, second], self.registry,
                                      now=10000, max_age=10000)

    def test_anchor_expected_registry_digest(self):
        raw = anchor(self.owner, self.owner_id, 1, "5" * 64, self.registry_sha, 100, ed.GENESIS)
        digest = hashlib.sha256(self.registry).hexdigest()
        self.verify_anchor(raw, self.registry, expected_registry_sha256=digest,
                         now=110, max_age=60)
        with self.assertRaisesRegex(ed.Invalid, "registry-digest-mismatch"):
            self.verify_anchor(raw, self.registry,
                             expected_registry_sha256="0" * 64,
                             now=110, max_age=60)

    def test_registry_duplicate_key_id_rejected(self):
        with self.assertRaisesRegex(ed.Invalid, "duplicate-key-id"):
            ed.Registry.from_document(registry([self.entries[0], self.entries[0]]))

    def test_float_payload_rejected(self):
        payload = owner_payload()
        payload["host_epoch"] = 1.5
        with self.assertRaisesRegex(ed.Invalid, "invalid-host-epoch"):
            self.verify(act("owner-authorization", self.owner, payload, sign=False),
                          self.registry)

    def test_authentication_covers_signed_at_even_inside_validity(self):
        raw = act("owner-authorization", self.owner, owner_payload())
        row = json.loads(raw)
        row["signed_at"] -= 1
        with self.assertRaisesRegex(ed.Invalid, "invalid-signature"):
            self.verify(envelope.canonical(row), self.registry)

    def test_registry_cannot_reuse_public_key_for_another_purpose_or_generation(self):
        for other in (entry("verifier-attestation", self.owner),
                      entry("owner-authorization", self.owner, generation=2)):
            with self.subTest(other=other["key_id"]):
                with self.assertRaisesRegex(ed.Invalid, "reused-public-key"):
                    ed.Registry.from_document(registry([self.entries[0], other]))

    def test_install_type_requires_install_object(self):
        for kind in ("install", "release.install"):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ed.Invalid, "invalid-install"):
                    ed.verify_act(act("owner-authorization", self.owner,
                                      owner_payload(type=kind)), self.registry,
                                  now=1000)

    def test_key_id_for_rotated_generation(self):
        self.assertIn("-2-", ed.key_id_for("owner-authorization",
                                           public_b64(self.owner), 2))

    def test_anchor_head_registry_digest_enforced(self):
        bad = anchor(self.owner, self.owner_id, 1, "5" * 64, "0" * 64, 100, ed.GENESIS)
        with self.assertRaisesRegex(ed.Invalid, "registry-digest-mismatch"):
            ed.verify_anchor(bad, self.registry, now=110, max_age=60)
        good = anchor(self.owner, self.owner_id, 1, "5" * 64,
                      hashlib.sha256(self.registry).hexdigest(), 100, ed.GENESIS)
        ed.verify_anchor(good, self.registry, now=110, max_age=60)

    def test_verify_act_requires_now(self):
        with self.assertRaises(TypeError):
            ed.verify_act(act("owner-authorization", self.owner, owner_payload()),
                          self.registry)

if __name__ == "__main__":
    unittest.main()
