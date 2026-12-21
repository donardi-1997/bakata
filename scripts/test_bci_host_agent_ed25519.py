"""Offline tests for the Host Agent Ed25519 act/anchor verifier.

Fixture keys are generated in memory per test run and never leave the
process.  No AWS, network, host, real key or service activation.
"""
import base64
import copy
import datetime
import hashlib
import json
from functools import lru_cache
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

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


NOW = datetime.datetime(2026, 12, 16, 12, 0, tzinfo=datetime.timezone.utc)
OWNER_SUB = "12345678-1234-1234-1234-123456789abc"
HOST = "bakata-prod-4gb"


def operation(*, sequence=1, epoch=1):
    parameters = {"profile": "host-health"}
    not_before = NOW - datetime.timedelta(minutes=1)
    return {
        "schema": envelope.SCHEMA, "operation_id": "a" * 64, "nonce": "b" * 64,
        "host_id": HOST, "host_epoch": epoch, "sequence": sequence,
        "type": "observe", "parameters": parameters,
        "parameters_sha256": hashlib.sha256(
            envelope.canonical(parameters)).hexdigest(),
        "not_before": not_before.isoformat(),
        "claim_before": (not_before + datetime.timedelta(minutes=15)).isoformat(),
        "approval": {"version_id": "approval-v1", "sha256": "c" * 64}}


def approval_row(op):
    return {"schema": envelope.APPROVAL_SCHEMA, "operation_id": op["operation_id"],
            "type": op["type"], "parameters_sha256": op["parameters_sha256"],
            "host_id": op["host_id"], "host_epoch": op["host_epoch"],
            "sequence": op["sequence"], "owner_sub": OWNER_SUB,
            "not_before": op["not_before"], "claim_before": op["claim_before"],
            "approved_at": op["not_before"]}


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class OwnerAnchorGateTests(unittest.TestCase):
    """The production claim path demands anchor, floor, digest and watermark."""

    def setUp(self):
        self.owner = owner_fixture_key()
        self.owner_id = key_id("owner-authorization", self.owner)
        self.registry = owner_fixture_registry()
        self.registry_sha = hashlib.sha256(self.registry).hexdigest()
        self.stamp = int(NOW.timestamp())
        self.op = operation()
        self.raw = envelope.canonical(signed_approval(self.op, approval_row(self.op)))
        self.destination = "s3://" + slot.BUCKET + "/" + slot.approval_key(
            HOST, self.op["operation_id"])

    def head(self, *, registry_sha=None, signer=None, anchored_at=None,
             seq=1, prev=None):
        signer = signer or self.owner
        return anchor(signer, self.owner_id, seq, "5" * 64,
                      registry_sha or self.registry_sha,
                      self.stamp - 60 if anchored_at is None else anchored_at,
                      ed.GENESIS if prev is None else prev)

    def trust(self, *, anchor_raw=None, previous=None, registry=None,
              floor=1000, max_age=3600, epoch=1, watermark=None, **override):
        registry = registry or self.registry
        document = owner_approval.parse_trust(owner_approval.trust_document(
            registry, updated_at_floor=floor, max_anchor_age=max_age,
            host_epoch=epoch, watermark=watermark))
        document.update(anchor=anchor_raw or self.head(),
                        previous_anchor=previous)
        document.update(override)
        return document

    def verify(self, trust=None, *, registry=None, raw=None, op=None, **kw):
        op = op or self.op
        registry = registry or self.registry
        trust = trust if trust is not None else self.trust()
        return owner_approval.verify(
            raw or self.raw, op, destination=self.destination,
            load_keys=lambda: registry, now=lambda: NOW,
            load_trust=lambda: trust, **kw)

    def unavailable(self, reason, **kw):
        with self.assertRaises(owner_approval.RegistryUnavailable) as caught:
            self.verify(**kw)
        self.assertEqual(str(caught.exception), reason)

    def test_fresh_claim_with_a_verified_anchor_is_accepted(self):
        self.assertEqual(self.verify()["operation_id"], self.op["operation_id"])

    def test_missing_or_unreadable_trust_refuses_the_claim(self):
        def broken():
            raise owner_approval.RegistryUnavailable("owner-registry-unavailable")
        with self.assertRaises(owner_approval.RegistryUnavailable):
            owner_approval.verify(
                self.raw, self.op, destination=self.destination,
                load_keys=lambda: self.registry, now=lambda: NOW,
                load_trust=broken)
        self.unavailable("owner-trust-unavailable", trust={"anchor": None})

    def test_stale_anchor_refuses_the_claim(self):
        old = self.head(anchored_at=self.stamp - 4000)
        self.unavailable("owner-anchor-anchor-stale", trust=self.trust(anchor_raw=old))

    def test_anchor_from_the_future_or_signed_by_another_key_is_refused(self):
        self.unavailable("owner-anchor-anchor-from-future",
                         trust=self.trust(anchor_raw=self.head(
                             anchored_at=self.stamp + 3600)))
        impostor = Ed25519PrivateKey.generate()
        self.unavailable("owner-anchor-invalid-anchor-signature",
                         trust=self.trust(anchor_raw=self.head(signer=impostor)))

    def test_registry_rollback_below_the_floor_is_refused(self):
        trust = self.trust()
        trust["registry_updated_at_floor"] = 2000   # registry says 1000
        self.unavailable("owner-anchor-registry-rollback", trust=trust)

    def test_restored_registry_without_the_current_revocations_is_refused(self):
        # A restored older registry still verifies the act, but its digest is
        # not the one the anchor and the root-written trust floor pin.
        newer = registry(json.loads(self.registry)["keys"], updated_at=2000)
        trust = self.trust(registry=newer, floor=2000)
        trust["anchor"] = self.head(registry_sha=hashlib.sha256(newer).hexdigest())
        self.unavailable("owner-anchor-registry-digest-mismatch", trust=trust)

    def test_registry_edited_after_anchoring_is_refused(self):
        edited = registry(json.loads(self.registry)["keys"], updated_at=1001)
        self.unavailable("owner-anchor-registry-digest-mismatch", registry=edited)

    def test_trust_digest_must_match_even_with_a_valid_anchor(self):
        trust = self.trust()
        trust["registry_sha256"] = "9" * 64
        self.unavailable("owner-anchor-registry-digest-mismatch", trust=trust)

    def test_watermark_floor_rejects_a_replayed_sequence(self):
        trust = self.trust(watermark={self.owner_id: 1})
        with self.assertRaisesRegex(ed.Invalid, "sequence-replay"):
            self.verify(trust)
        ok = self.trust(watermark={self.owner_id: 0 + 1})
        op = operation(sequence=2)
        raw = envelope.canonical(signed_approval(op, approval_row(op)))
        self.verify(ok, op=op, raw=raw)

    def test_older_epoch_than_the_trust_floor_is_refused(self):
        self.unavailable("owner-watermark-epoch-regression",
                         trust=self.trust(epoch=2))

    def test_a_restored_custody_set_from_an_older_epoch_is_refused(self):
        # Registry, trust and anchor restored together are mutually consistent
        # and fresh enough, but Control (not the host) now operates at epoch 2:
        # the owner-signed approval carries that epoch, so the restored set
        # cannot be trusted for it. Every revocation/rotation advances the epoch.
        op = operation(epoch=2)
        raw = envelope.canonical(signed_approval(op, approval_row(op)))
        self.unavailable("owner-trust-stale-epoch",
                         trust=self.trust(epoch=1, watermark={self.owner_id: 9}),
                         op=op, raw=raw)
        # The set installed for the current epoch is accepted.
        self.verify(self.trust(epoch=2), op=op, raw=raw)

    def test_trust_successor_must_advance_the_epoch_when_the_registry_changes(self):
        older = owner_approval.trust_document(
            self.registry, updated_at_floor=1000, max_anchor_age=3600,
            host_epoch=1, watermark={self.owner_id: 4})
        revoked = registry(json.loads(self.registry)["keys"], updated_at=2000)

        def successor(**kw):
            args = dict(updated_at_floor=2000, max_anchor_age=3600, host_epoch=2)
            args.update(kw)
            return owner_approval.trust_document(revoked, **args)
        owner_approval.check_trust_succession(older, successor())
        for bad, reason in (
                (successor(host_epoch=1), "trust-epoch-not-advanced"),
                (owner_approval.trust_document(
                    self.registry, updated_at_floor=900, max_anchor_age=3600,
                    host_epoch=2), "trust-regression"),
                (successor(host_epoch=0 + 1, updated_at_floor=1500),
                 "trust-epoch-not-advanced")):
            with self.assertRaisesRegex(ed.Invalid, reason):
                owner_approval.check_trust_succession(older, bad)
        same_registry_lower_mark = owner_approval.trust_document(
            self.registry, updated_at_floor=1000, max_anchor_age=3600,
            host_epoch=1, watermark={self.owner_id: 3})
        with self.assertRaisesRegex(ed.Invalid, "trust-watermark-regression"):
            owner_approval.check_trust_succession(older, same_registry_lower_mark)
        with self.assertRaisesRegex(ed.Invalid, "trust-regression"):
            owner_approval.check_trust_succession(successor(), older)

    def test_the_approval_still_has_to_verify_after_the_anchor(self):
        tampered = json.loads(self.raw)
        tampered["owner_act"]["signature_ed25519"] = b64(b"\x00" * 64)
        with self.assertRaisesRegex(ed.Invalid, "invalid-signature"):
            self.verify(raw=envelope.canonical(tampered))

    def test_trust_document_is_closed_and_bounded(self):
        raw = owner_approval.trust_document(
            self.registry, updated_at_floor=1000, max_anchor_age=3600,
            host_epoch=1, watermark={self.owner_id: 3})
        self.assertEqual(owner_approval.parse_trust(raw)["watermark"],
                         {self.owner_id: 3})
        row = json.loads(raw)
        for mutate in (lambda r: r.update(extra=1),
                       lambda r: r.update(max_anchor_age=10 ** 9),
                       lambda r: r.update(host_epoch=0),
                       lambda r: r.update(registry_sha256="xyz"),
                       lambda r: r.update(watermark={"bad": 1}),
                       lambda r: r.update(schema="other")):
            bad = json.loads(raw)
            mutate(bad)
            with self.assertRaises(owner_approval.RegistryUnavailable):
                owner_approval.parse_trust(envelope.canonical(bad))
        with self.assertRaises(owner_approval.RegistryUnavailable):
            owner_approval.parse_trust(b" " + raw)
        with self.assertRaisesRegex(ed.Invalid, "registry-rollback"):
            owner_approval.trust_document(
                self.registry, updated_at_floor=5000, max_anchor_age=3600,
                host_epoch=1)
        del row

    def custody(self, files):
        def read(path, *, optional=False):
            if path in files:
                return files[path]
            if optional:
                return None
            raise owner_approval.RegistryUnavailable("owner-registry-unavailable")
        return read

    def test_production_loader_is_strict_without_any_injected_trust(self):
        trust = self.trust()
        files = {owner_approval.REGISTRY_PATH: self.registry,
                 owner_approval.TRUST_PATH: owner_approval.trust_document(
                     self.registry, updated_at_floor=1000, max_anchor_age=3600,
                     host_epoch=1),
                 owner_approval.ANCHOR_PATH: trust["anchor"]}
        with patch.object(owner_approval, "_custody_file", self.custody(files)):
            result = owner_approval.verify(
                self.raw, self.op, destination=self.destination,
                load_keys=owner_approval.load_registry, now=lambda: NOW)
            self.assertEqual(result["operation_id"], self.op["operation_id"])
            for missing in (owner_approval.ANCHOR_PATH,
                            owner_approval.TRUST_PATH):
                partial = {k: v for k, v in files.items() if k != missing}
                with patch.object(owner_approval, "_custody_file",
                                  self.custody(partial)):
                    with self.assertRaises(owner_approval.RegistryUnavailable):
                        owner_approval.verify(
                            self.raw, self.op, destination=self.destination,
                            load_keys=owner_approval.load_registry,
                            now=lambda: NOW)

    def test_production_loader_refuses_a_registry_that_is_not_the_pinned_one(self):
        other = registry(json.loads(self.registry)["keys"], updated_at=1500)
        files = {owner_approval.REGISTRY_PATH: other,
                 owner_approval.TRUST_PATH: owner_approval.trust_document(
                     self.registry, updated_at_floor=1000, max_anchor_age=3600,
                     host_epoch=1),
                 owner_approval.ANCHOR_PATH: self.head()}
        with patch.object(owner_approval, "_custody_file", self.custody(files)):
            with self.assertRaises(owner_approval.RegistryUnavailable):
                owner_approval.verify(
                    self.raw, self.op, destination=self.destination,
                    load_keys=owner_approval.load_registry, now=lambda: NOW)

    def test_injected_key_source_is_the_offline_fixture_seam(self):
        # Offline fixtures replace the whole key source in-process and stay
        # unanchored; only the genuine loader (or an explicit trust loader) is
        # reachable from the runtime, and both are strict (tests above).
        result = owner_approval.verify(
            self.raw, self.op, destination=self.destination,
            load_keys=lambda: self.registry, now=lambda: NOW)
        self.assertEqual(result["operation_id"], self.op["operation_id"])
        self.assertIs(owner_approval._PRODUCTION_LOADER,
                      owner_approval.load_registry)

    def test_runtime_reader_treats_custody_failure_as_recoverable(self):
        reader = slot.ApprovalReader(object(), HOST, now=lambda: NOW)
        self.assertIs(reader.load_owner_keys, None)
        self.assertTrue(issubclass(owner_approval.RegistryUnavailable,
                                   RuntimeError))


def pins_for(entries, *, revoked=None):
    """Control-side pins (release_dual_approval layout) for registry entries."""
    roles = {"owner-authorization": "owner", "verifier-attestation": "verifier"}
    pins = {"owner": {}, "verifier": {}}
    for item in entries:
        role = roles.get(item["purpose"])
        if role is None:
            continue
        raw = base64.urlsafe_b64decode(item["public_key"] + "==")
        pins[role][role + "-" + item["key_id"][-12:]] = {
            "public_key_b64": base64.b64encode(raw).decode("ascii"),
            "fingerprint": hashlib.sha256(raw).hexdigest(),
            "revoked": item["revoked_at"] is not None,
            "valid_from": datetime.datetime.fromtimestamp(
                item["not_before"], datetime.timezone.utc).isoformat(),
            "valid_until": datetime.datetime.fromtimestamp(
                item["not_after"], datetime.timezone.utc).isoformat()}
    return pins


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class RegistryCeremonyTests(unittest.TestCase):
    """Offline-verifiable rotation, revocation and Control pin binding."""

    def setUp(self):
        self.owner = Ed25519PrivateKey.generate()
        self.verifier = Ed25519PrivateKey.generate()
        self.host = Ed25519PrivateKey.generate()
        self.next_owner = Ed25519PrivateKey.generate()
        self.entries = [entry("owner-authorization", self.owner),
                        entry("verifier-attestation", self.verifier),
                        entry("host-identity", self.host)]
        self.registry = registry(self.entries, updated_at=1000)

    def test_rotation_extends_and_revokes_without_lifting_anything(self):
        rotated = [dict(self.entries[0], revoked_at=600), self.entries[1],
                   self.entries[2],
                   entry("owner-authorization", self.next_owner, generation=2)]
        new = registry(rotated, updated_at=2000)
        ed.check_registry_succession(self.registry, new)
        # A later restore of the old document is not a valid successor.
        with self.assertRaisesRegex(ed.Invalid, "registry-not-newer"):
            ed.check_registry_succession(new, self.registry)

    def test_succession_rejects_removed_unrevoked_or_moved_keys(self):
        revoked = registry([dict(self.entries[0], revoked_at=600)]
                           + self.entries[1:], updated_at=2000)
        with self.assertRaisesRegex(ed.Invalid, "registry-not-newer"):
            ed.check_registry_succession(revoked, revoked)
        lifted = registry(self.entries, updated_at=3000)
        with self.assertRaisesRegex(ed.Invalid, "registry-revocation-lifted"):
            ed.check_registry_succession(revoked, lifted)
        moved = registry([dict(self.entries[0], revoked_at=700)]
                         + self.entries[1:], updated_at=3000)
        with self.assertRaisesRegex(ed.Invalid, "registry-revocation-lifted"):
            ed.check_registry_succession(revoked, moved)
        removed = registry(self.entries[1:], updated_at=2000)
        with self.assertRaisesRegex(ed.Invalid, "registry-key-removed"):
            ed.check_registry_succession(self.registry, removed)
        shifted = registry([dict(self.entries[0], not_after=99999)]
                           + self.entries[1:], updated_at=2000)
        with self.assertRaisesRegex(ed.Invalid, "registry-key-changed"):
            ed.check_registry_succession(self.registry, shifted)

    def test_host_registry_matches_control_pins_in_both_directions(self):
        pins = pins_for(self.entries)
        matched = ed.registry_matches_pins(self.registry, pins)
        self.assertEqual(len(matched["owner"]), 1)
        self.assertEqual(len(matched["verifier"]), 1)

    def test_binding_failures_are_specific(self):
        def reason(registry_document, pins):
            with self.assertRaises(ed.Invalid) as caught:
                ed.registry_matches_pins(registry_document, pins)
            return str(caught.exception)

        good = pins_for(self.entries)
        no_owner = dict(good, owner={})
        self.assertEqual(reason(self.registry, no_owner), "control-pin-missing")
        self.assertEqual(reason(self.registry, "pins"), "control-pins-unavailable")
        swapped = {role: dict(values) for role, values in good.items()}
        name = next(iter(swapped["owner"]))
        swapped["owner"][name] = dict(
            swapped["owner"][name],
            public_key_b64=base64.b64encode(b"\x07" * 32).decode("ascii"))
        self.assertEqual(reason(self.registry, swapped), "control-pin-key-mismatch")
        window = {role: dict(values) for role, values in good.items()}
        window["owner"][name] = dict(
            window["owner"][name], valid_until="2030-01-01T00:00:00+00:00")
        self.assertEqual(reason(self.registry, window),
                         "control-pin-validity-mismatch")
        flag = copy.deepcopy(good)
        flag["verifier"][next(iter(flag["verifier"]))]["revoked"] = True
        self.assertEqual(reason(self.registry, flag),
                         "control-pin-revocation-mismatch")
        extra = copy.deepcopy(good)
        stray = entry("owner-authorization", Ed25519PrivateKey.generate(),
                      generation=3)
        extra["owner"].update(pins_for([stray])["owner"])
        self.assertEqual(reason(self.registry, extra),
                         "control-pin-not-in-host-registry")

    def test_host_identity_keys_are_host_only(self):
        pins = pins_for(self.entries)
        self.assertEqual(set(pins), {"owner", "verifier"})
        ed.registry_matches_pins(self.registry, pins)

    def test_revocation_must_be_present_on_both_sides(self):
        revoked = registry([dict(self.entries[0], revoked_at=600)]
                           + self.entries[1:], updated_at=2000)
        with self.assertRaisesRegex(ed.Invalid, "control-pin-revocation-mismatch"):
            ed.registry_matches_pins(revoked, pins_for(self.entries))
        ed.registry_matches_pins(revoked, pins_for(
            [dict(self.entries[0], revoked_at=600)] + self.entries[1:]))


def observer_payload(**overrides):
    payload = {"correlation_id": "gen15-review", "operation_id": "a" * 64,
               "receipt_sha256": "b" * 64, "evidence_sha256": "c" * 64,
               "observed_at": 450, "observer_identity": "obs-1",
               "execution_authorized": False}
    payload.update(overrides)
    return payload


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class ObserverPurposeTests(unittest.TestCase):
    """BC-7: ``observer-attestation`` is an independent purpose and key."""

    def setUp(self):
        self.owner = Ed25519PrivateKey.generate()
        self.verifier = Ed25519PrivateKey.generate()
        self.host = Ed25519PrivateKey.generate()
        self.observer = Ed25519PrivateKey.generate()
        self.entries = [entry("owner-authorization", self.owner),
                        entry("verifier-attestation", self.verifier),
                        entry("host-identity", self.host),
                        entry("observer-attestation", self.observer)]
        self.registry = registry(self.entries)
        self.kid = key_id("observer-attestation", self.observer)

    def verify(self, raw, reg=None, **kw):
        kw.setdefault("now", 1000)
        return ed.verify_act(raw, reg or self.registry, **kw)

    def reason(self, raw, reg=None, **kw):
        with self.assertRaises(ed.Invalid) as caught:
            self.verify(raw, reg, **kw)
        return str(caught.exception)

    def test_purpose_set_is_closed_and_includes_the_observer(self):
        self.assertEqual(ed.PURPOSES, {
            "owner-authorization", "verifier-attestation", "host-identity",
            "observer-attestation"})
        self.assertEqual(set(ed.PAYLOAD_FIELDS), set(ed.PURPOSES))
        self.assertEqual(set(ed.OPTIONAL_PAYLOAD_FIELDS), set(ed.PURPOSES))
        with self.assertRaises(ed.Invalid):
            ed.key_id_for("observer", public_b64(self.observer))

    def test_observer_act_valid(self):
        result = self.verify(act("observer-attestation", self.observer,
                                 observer_payload()))
        self.assertEqual(result, {self.kid: 1})

    def test_observer_act_cannot_authorize_execution_or_extend_the_payload(self):
        self.assertEqual(
            self.reason(act("observer-attestation", self.observer,
                            observer_payload(execution_authorized=True))),
            "attestation-cannot-authorize-execution")
        self.assertEqual(
            self.reason(act("observer-attestation", self.observer,
                            observer_payload(deployment_verified=True))),
            "invalid-payload-fields")

    def test_each_other_key_cannot_sign_as_observer(self):
        for private, purpose in ((self.owner, "owner-authorization"),
                                 (self.verifier, "verifier-attestation"),
                                 (self.host, "host-identity")):
            raw = act("observer-attestation", private, observer_payload(),
                      kid=key_id(purpose, private))
            self.assertEqual(self.reason(raw), "key-purpose-mismatch")

    def test_observer_key_cannot_sign_any_other_purpose(self):
        cases = ((owner_payload(), "owner-authorization"),
                 (verifier_payload(), "verifier-attestation"),
                 (host_payload(), "host-identity"))
        for payload, purpose in cases:
            raw = act(purpose, self.observer, payload, kid=self.kid)
            self.assertEqual(self.reason(raw), "key-purpose-mismatch")

    def test_other_purposes_payloads_are_not_observer_payloads(self):
        for payload in (owner_payload(), verifier_payload(), host_payload()):
            raw = act("observer-attestation", self.observer, payload)
            self.assertEqual(self.reason(raw), "invalid-payload-fields")

    def test_domain_separation_blocks_purpose_relabelling(self):
        raw = json.loads(act("observer-attestation", self.observer,
                             observer_payload()))
        raw["purpose"] = "verifier-attestation"
        raw["payload"] = verifier_payload()
        self.assertIn(self.reason(envelope.canonical(raw)),
                      ("key-purpose-mismatch", "invalid-signature"))

    def test_invalid_signature_rejected(self):
        raw = json.loads(act("observer-attestation", self.observer,
                             observer_payload()))
        raw["payload"]["evidence_sha256"] = "d" * 64
        self.assertEqual(self.reason(envelope.canonical(raw)), "invalid-signature")
        self.assertEqual(self.reason(act("observer-attestation", self.observer,
                                         observer_payload(), sign=False)),
                         "invalid-signature")

    def test_revoked_observer_key_rejected_but_history_survives(self):
        revoked = registry([dict(item, revoked_at=400)
                            if item["purpose"] == "observer-attestation" else item
                            for item in self.entries], updated_at=2000)
        self.assertEqual(
            self.reason(act("observer-attestation", self.observer,
                            observer_payload(), signed_at=500), revoked),
            "key-revoked-at-signed-at")
        self.assertEqual(self.verify(
            act("observer-attestation", self.observer, observer_payload(),
                signed_at=300), revoked), {self.kid: 1})

    def test_replayed_observer_act_rejected(self):
        raw = act("observer-attestation", self.observer, observer_payload())
        watermark = self.verify(raw)
        self.assertEqual(self.reason(raw, watermark=watermark), "sequence-replay")

    def test_registry_refuses_the_same_key_under_observer_and_another_purpose(self):
        for other in ("owner-authorization", "verifier-attestation",
                      "host-identity"):
            clash = registry(self.entries + [
                entry(other, self.observer, generation=2)], updated_at=1500)
            with self.assertRaisesRegex(ed.Invalid, "reused-public-key"):
                ed.Registry.from_document(clash)

    def independent(self, **overrides):
        args = {"observer_identity": "obs-1", "owner_identity": "own-1",
                "verifier_identity": "ver-1"}
        args.update(overrides)
        return ed.check_observer_independence(self.registry, self.kid, **args)

    def test_independent_observer_accepted(self):
        self.assertEqual(self.independent().key_id, self.kid)

    def test_observer_equal_to_owner_or_verifier_identity_rejected(self):
        for overrides in ({"owner_identity": "obs-1"},
                          {"verifier_identity": "obs-1"}):
            with self.assertRaisesRegex(ed.Invalid, "observer-not-independent"):
                self.independent(**overrides)

    def test_observer_key_equal_to_other_purpose_key_rejected(self):
        # The registry loader forbids this shape; the verifier-time check must
        # hold even for a registry object built by other means.
        for purpose in ("owner-authorization", "verifier-attestation",
                        "host-identity"):
            registry_object = ed.Registry.from_document(self.registry)
            twin = ed.RegisteredKey(purpose + "-9-" + "0" * 12, purpose,
                                    public_b64(self.observer), 100, 10000, None)
            registry_object.keys[twin.key_id] = twin
            with patch.object(ed.Registry, "from_document",
                              return_value=registry_object):
                with self.assertRaisesRegex(ed.Invalid, "observer-not-independent"):
                    self.independent()

    def test_independence_requires_an_observer_purpose_key(self):
        for private, purpose in ((self.owner, "owner-authorization"),
                                 (self.verifier, "verifier-attestation"),
                                 (self.host, "host-identity")):
            with self.assertRaisesRegex(ed.Invalid, "key-purpose-mismatch"):
                ed.check_observer_independence(
                    self.registry, key_id(purpose, private),
                    observer_identity="obs-1", owner_identity="own-1",
                    verifier_identity="ver-1")
        with self.assertRaisesRegex(ed.Invalid, "unknown-key-id"):
            ed.check_observer_independence(
                self.registry, "observer-attestation-7-" + "0" * 12,
                observer_identity="obs-1", owner_identity="own-1",
                verifier_identity="ver-1")

    def test_control_pins_bind_the_observer_role_both_ways(self):
        pins = pins_for(self.entries)
        raw = base64.urlsafe_b64decode(self.entries[3]["public_key"] + "==")
        pins["observer"] = {"observer-key-1": {
            "public_key_b64": base64.b64encode(raw).decode("ascii"),
            "fingerprint": hashlib.sha256(raw).hexdigest(), "revoked": False,
            "valid_from": datetime.datetime.fromtimestamp(
                100, datetime.timezone.utc).isoformat(),
            "valid_until": datetime.datetime.fromtimestamp(
                10000, datetime.timezone.utc).isoformat()}}
        matched = ed.registry_matches_pins(self.registry, pins)
        self.assertEqual(len(matched["observer"]), 1)
        # Host-identity stays Host-only; the observer must be pinned by Control.
        pins["observer"] = {}
        with self.assertRaisesRegex(ed.Invalid, "control-pin-missing"):
            ed.registry_matches_pins(self.registry, pins)


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class ControlPinsFromRegistryTests(unittest.TestCase):
    """Control derives its pins from its own registry, never from the Host copy."""

    def setUp(self):
        self.owner = Ed25519PrivateKey.generate()
        self.verifier = Ed25519PrivateKey.generate()
        self.observer = Ed25519PrivateKey.generate()
        self.host = Ed25519PrivateKey.generate()
        self.entries = [
            entry("owner-authorization", self.owner, not_before=100,
                  not_after=9000),
            entry("verifier-attestation", self.verifier, not_before=200,
                  not_after=8000),
            entry("observer-attestation", self.observer, not_before=300,
                  not_after=7000, revoked_at=600),
            entry("host-identity", self.host, not_before=400, not_after=6000)]

    def test_projects_every_role_with_exact_validity_and_revocation(self):
        pins = ed.control_pins_from_registry(registry(self.entries))
        self.assertEqual(set(pins),
                         {"owner", "verifier", "observer", "host-identity"})
        expected = {"owner": self.entries[0], "verifier": self.entries[1],
                    "observer": self.entries[2],
                    "host-identity": self.entries[3]}
        for role, item in expected.items():
            projected = pins[role][item["key_id"]]
            raw = base64.urlsafe_b64decode(item["public_key"] + "==")
            self.assertEqual(projected["public_key_b64"],
                             base64.b64encode(raw).decode("ascii"))
            self.assertEqual(projected["fingerprint"],
                             hashlib.sha256(raw).hexdigest())
            self.assertEqual(projected["revoked"],
                             item["revoked_at"] is not None)
            self.assertEqual(
                projected["valid_from"],
                datetime.datetime.fromtimestamp(
                    item["not_before"], datetime.timezone.utc).isoformat())
            self.assertEqual(
                projected["valid_until"],
                datetime.datetime.fromtimestamp(
                    item["not_after"], datetime.timezone.utc).isoformat())

    def test_projection_binds_bidirectionally_to_the_registry(self):
        document = registry(self.entries)
        matched = ed.registry_matches_pins(
            document, ed.control_pins_from_registry(document))
        self.assertEqual(len(matched["owner"]), 1)
        self.assertEqual(len(matched["verifier"]), 1)
        self.assertEqual(len(matched["observer"]), 1)

    def test_invalid_registry_is_rejected(self):
        with self.assertRaises(ed.Invalid):
            ed.control_pins_from_registry(registry([{"key_id": "orphan"}]))

    def test_projection_excludes_host_identity_from_control_binding(self):
        pins = ed.control_pins_from_registry(registry(self.entries))
        pins["host-identity"].clear()
        ed.registry_matches_pins(registry(self.entries), pins)

    def test_tampered_projection_is_rejected(self):
        pins = ed.control_pins_from_registry(registry(self.entries))
        pins["owner"][self.entries[0]["key_id"]]["valid_until"] = (
            "2099-01-01T00:00:00+00:00")
        with self.assertRaises(ed.Invalid):
            ed.registry_matches_pins(registry(self.entries), pins)


if __name__ == "__main__":
    unittest.main()
