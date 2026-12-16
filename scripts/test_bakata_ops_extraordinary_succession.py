"""Offline tests for the extraordinary Gen15 -> Gen16 succession.

No AWS, no SSM send, no real latch: the versioned in-memory S3 fake from
the coordinator suite provides real IfMatch/IfNoneMatch CAS semantics.
Ed25519 keys here are synthetic test keys generated in-process; production
code contains no key generation and no signing.
"""
import base64
import copy
import datetime as dt
import fnmatch
import hashlib
import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))

import release_dispatch_latch as latch  # noqa: E402
import release_dual_approval as dual  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_recovery_coordinator as coordinator  # noqa: E402
import release_request_api as requests  # noqa: E402
from test_bakata_ops_preflight import admission_preflight  # noqa: E402
from test_bakata_ops_recovery_coordinator import (  # noqa: E402
    CLOCK_ANCHOR_DIGEST, COI_CUSTODIAN, COI_IMPLEMENTER, COI_REVIEWER,
    OBS_CONTROL, SESSION_CONTROL_ARN, SESSION_HOST_ARN, FakeS3)
import release_observer_evidence as observer  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
OLD_CID = "1" * 64
OLD_CMD = "660a307b-1111-4111-8111-111111111115"
OLD_NONCE = "a" * 64
OLD_SHA = "a" * 40
NEW_SHA = "5" * 40
OWNER = "11111111-1111-4111-8111-111111111111"
OTHER_OWNER = "44444444-4444-4444-8444-444444444444"
VERIFIER = "22222222-2222-4222-8222-222222222222"
CHALLENGE16 = "8" * 64
NONCE16 = "9" * 64
PREV_TARGET = "/srv/bakata/releases/" + "6" * 40 + "-" + "b" * 64
HAS_CRYPTO = importlib.util.find_spec("cryptography") is not None


def _private():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey)
    return Ed25519PrivateKey.generate()


def _raw_public(private):
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class Signer:
    """Synthetic test signer; test-only key material, never persisted."""

    def __init__(self, role, signer_id, key_id, private=None):
        self.role = role
        self.signer_id = signer_id
        self.key_id = key_id
        self.private = private if private is not None else _private()
        self.public_raw = _raw_public(self.private)
        self.fingerprint = hashlib.sha256(self.public_raw).hexdigest()

    def pinned_entry(self, *, revoked=False, valid_from=None, valid_until=None):
        return {
            "public_key_b64": base64.b64encode(self.public_raw).decode(),
            "fingerprint": self.fingerprint, "revoked": revoked,
            "valid_from": (valid_from or (NOW - dt.timedelta(days=1))).isoformat(),
            "valid_until": (valid_until or (NOW + dt.timedelta(days=365))).isoformat()}

    def approve(self, payload, purpose, *, signed_at=None, payload_sha256=None):
        digest = payload_sha256 or dual.payload_sha256(payload)
        message = dual.signing_message(role=self.role, purpose=purpose,
                                       payload_sha256=digest)
        return {
            "schema": dual.SCHEMA, "purpose": purpose, "role": self.role,
            "signer_id": self.signer_id, "key_id": self.key_id,
            "fingerprint": self.fingerprint, "payload_sha256": digest,
            "signature_b64": base64.b64encode(
                self.private.sign(message)).decode(),
            "signed_at": (signed_at or NOW).isoformat() if signed_at is None
            or isinstance(signed_at, dt.datetime) else signed_at,
            "execution_authorized": False}


@unittest.skipUnless(HAS_CRYPTO, "cryptography is required for synthetic Ed25519 tests")
class DualApprovalTests(unittest.TestCase):
    def setUp(self):
        self.owner = Signer("owner", OWNER, "owner-test-1")
        self.verifier = Signer("verifier", VERIFIER, "verifier-test-1")
        self.pinned = {"owner": {"owner-test-1": self.owner.pinned_entry()},
                       "verifier": {"verifier-test-1": self.verifier.pinned_entry()}}
        self.payload = {"purpose": dual.RESERVE_PURPOSE, "generation": 16}
        self.digest = dual.payload_sha256(self.payload)

    def approvals(self, payload=None, digest=None):
        payload = self.payload if payload is None else payload
        return (self.owner.approve(payload, dual.PURPOSE_RESERVE_OWNER,
                                   payload_sha256=digest),
                self.verifier.approve(payload, dual.PURPOSE_RESERVE_VERIFIER,
                                      payload_sha256=digest))

    def verify(self, owner, verifier, **changes):
        kwargs = {"expected_payload_sha256": self.digest,
                  "owner_purpose": dual.PURPOSE_RESERVE_OWNER,
                  "verifier_purpose": dual.PURPOSE_RESERVE_VERIFIER,
                  "pinned_keys": self.pinned, "now": NOW}
        kwargs.update(changes)
        return dual.verify_dual(owner, verifier, **kwargs)

    def test_valid_dual_approval_verifies(self):
        owner, verifier = self.approvals()
        self.assertEqual(self.verify(owner, verifier)[0]["signer_id"], OWNER)

    def test_one_signature_and_opaque_hex_are_rejected(self):
        owner, verifier = self.approvals()
        with self.assertRaisesRegex(dual.ApprovalBlocked, "approval-invalid"):
            self.verify(owner, owner)  # verifier slot holds an owner record
        opaque = dict(owner, signature_b64="a" * 64)
        with self.assertRaisesRegex(dual.ApprovalBlocked, "opaque"):
            self.verify(opaque, verifier)
        legacy = dict(owner)
        legacy["attestation"] = "a" * 64
        with self.assertRaisesRegex(dual.ApprovalBlocked, "approval-invalid"):
            self.verify(legacy, verifier)

    def test_two_signatures_of_same_person_or_key_are_rejected(self):
        owner, _v = self.approvals()
        same_person = Signer("verifier", OWNER, "verifier-test-2")
        self.pinned["verifier"]["verifier-test-2"] = same_person.pinned_entry()
        same_person_row = same_person.approve(
            self.payload, dual.PURPOSE_RESERVE_VERIFIER,
            payload_sha256=self.digest)
        with self.assertRaisesRegex(dual.ApprovalBlocked, "not-independent"):
            self.verify(owner, same_person_row)
        same_key = Signer("verifier", VERIFIER, "verifier-test-3",
                          private=self.owner.private)
        self.pinned["verifier"]["verifier-test-3"] = same_key.pinned_entry()
        same_key_row = same_key.approve(
            self.payload, dual.PURPOSE_RESERVE_VERIFIER,
            payload_sha256=self.digest)
        with self.assertRaisesRegex(dual.ApprovalBlocked, "not-independent"):
            self.verify(owner, same_key_row)

    def test_wrong_purpose_payload_key_and_validity_are_rejected(self):
        owner, verifier = self.approvals()
        wrong_purpose = self.owner.approve(
            self.payload, dual.PURPOSE_CLOSEOUT_OWNER,
            payload_sha256=self.digest)
        with self.assertRaisesRegex(dual.ApprovalBlocked, "approval-invalid"):
            self.verify(wrong_purpose, verifier)
        tampered = dict(self.payload, generation=17)
        signed_other = self.approvals(payload=tampered, digest=dual.payload_sha256(tampered))
        with self.assertRaisesRegex(dual.ApprovalBlocked, "approval-invalid"):
            self.verify(*signed_other)
        forged = dict(owner, fingerprint="f" * 64)
        with self.assertRaisesRegex(dual.ApprovalBlocked, "key-mismatch"):
            self.verify(forged, verifier)
        unknown = dict(owner, key_id="owner-unknown")
        with self.assertRaisesRegex(dual.ApprovalBlocked, "unpinned"):
            self.verify(unknown, verifier)
        revoked = copy.deepcopy(self.pinned)
        revoked["owner"]["owner-test-1"]["revoked"] = True
        with self.assertRaisesRegex(dual.ApprovalBlocked, "revoked"):
            self.verify(owner, verifier, pinned_keys=revoked)
        expired = copy.deepcopy(self.pinned)
        expired["owner"]["owner-test-1"]["valid_until"] = (
            NOW - dt.timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(dual.ApprovalBlocked, "outside-validity"):
            self.verify(owner, verifier, pinned_keys=expired)
        flipped = bytearray(base64.b64decode(owner["signature_b64"]))
        flipped[0] ^= 1
        bad_sig = dict(owner, signature_b64=base64.b64encode(bytes(flipped)).decode())
        with self.assertRaisesRegex(dual.ApprovalBlocked, "signature-invalid"):
            self.verify(bad_sig, verifier)


class DispatcherPolicyTests(unittest.TestCase):
    """Offline IAM contract for the dispatcher identity (no AWS calls)."""

    def test_pinned_version_reads_and_bounded_closeout_absence(self):
        doc = json.loads((ROOT / "infra/iam/bakata-prod-dispatcher.proposed.json")
                         .read_text())
        statements = doc["inline_policy"]["Statement"]
        # This file only widens Allow reads; no Deny statement is touched.
        self.assertTrue(all(row["Effect"] == "Allow" for row in statements))
        by_sid = {row["Sid"]: row for row in statements}
        bucket = "arn:aws:s3:::" + requests.BUCKET
        account = {"s3:ResourceAccount": requests.ACCOUNT}
        history = by_sid["ReadPinnedDispatchHistory"]
        self.assertEqual(history["Action"], "s3:GetObjectVersion")
        self.assertEqual(
            history["Resource"],
            bucket + "/observability/releases/production/dispatch-history/*")
        self.assertEqual(history["Condition"], {"StringEquals": account})
        dossier = by_sid["ReadRecoveryDossierVersion"]
        self.assertEqual(dossier["Action"], "s3:GetObjectVersion")
        self.assertEqual(
            dossier["Resource"],
            bucket + "/observability/releases/production/dispatch-closeout/recovery/*")
        self.assertEqual(dossier["Condition"], {"StringEquals": account})
        absence = by_sid["ProveCloseoutAbsence"]
        self.assertEqual(absence["Action"], "s3:ListBucketVersions")
        self.assertEqual(absence["Resource"], bucket)
        self.assertEqual(absence["Condition"]["StringEquals"], account)
        pattern = absence["Condition"]["StringLike"]["s3:prefix"]
        self.assertEqual(
            pattern,
            "observability/releases/production/dispatch-closeout/*.json")
        self.assertEqual(absence["Condition"]["NumericEquals"],
                         {"s3:max-keys": "1"})
        self.assertEqual(absence["Condition"]["Null"], {
            "s3:delimiter": "true", "s3:key-marker": "true",
            "s3:version-id-marker": "true", "s3:start-after": "true"})
        self.assertNotIn("NumericLessThanEquals", absence["Condition"])
        exact_key = ("observability/releases/production/dispatch-closeout/"
                     + "1" * 64 + ".json")
        self.assertTrue(fnmatch.fnmatchcase(exact_key, pattern))
        self.assertNotIn("s3:ListBucket",
                         {row["Action"] for row in statements})


@unittest.skipUnless(HAS_CRYPTO, "cryptography is required for synthetic Ed25519 tests")
class ExtraordinaryHarness(unittest.TestCase):
    def setUp(self):
        self.client = FakeS3()
        self.store = latch.DispatchLatch(self.client)
        self.dossier = recovery.RecoveryDossier(self.client)
        self.owner_signer = Signer("owner", OWNER, "owner-test-1")
        self.verifier_signer = Signer("verifier", VERIFIER, "verifier-test-1")
        self.observer_signer = Signer("observer", OBS_CONTROL, "observer-test-1")
        self.pinned = {
            "owner": {"owner-test-1": self.owner_signer.pinned_entry()},
            "verifier": {"verifier-test-1": self.verifier_signer.pinned_entry()},
            "observer": {"observer-test-1": self.observer_signer.pinned_entry()}}
        self.coord = coordinator.RecoveryCoordinator(
            store=self.store, dossier=self.dossier, pinned_keys=self.pinned)
        self.dispatcher = latch.DispatchLatch(self.client)
        self.old = self.seed_failed_generation()
        self._entry_seq = 0
        self._fence_challenge = None
        self._fence_rows = None

    def seed_failed_generation(self):
        row = {"schema": latch.SCHEMA, "target": "production",
               "correlation_id": OLD_CID, "request_sha256": "b" * 64,
               "generation": 15, "nonce": OLD_NONCE, "run_id": 101,
               "run_attempt": 1, "phase": "command-recorded",
               "command_id": OLD_CMD,
               "updated_at": (NOW - dt.timedelta(minutes=30)).isoformat(),
               "execution_authorized": False}
        raw = requests._canonical(row)
        latch_obj = self.client.seed(latch.KEY, raw)
        # Historical admission is v1: it carries no pre-send baseline and
        # must never be "filled" into one.
        history_claim = dict(row, phase="reserved", command_id=None,
                             updated_at=(NOW - dt.timedelta(minutes=59)).isoformat())
        record = {"schema": latch.HISTORY_SCHEMA, "claim": history_claim,
                  "request_version": "intake-v15"}
        self.history_raw = requests._canonical(record)
        self.history = self.client.seed(
            latch.HISTORY_PREFIX + OLD_CID + ".json", self.history_raw)
        return {"row": row, "etag": latch_obj["ETag"],
                "version_id": latch_obj["VersionId"]}

    # -- evidence builders ---------------------------------------------------

    def baseline_decision(self, **changes):
        send_at = self.old["row"]["updated_at"]
        entries = []
        for source in sorted(recovery.BASELINE_SOURCES):
            blob = self.dossier.put_evidence(
                OLD_CID, requests._canonical(
                    {"source": source, "outcome": "never-captured",
                     "synthetic": True}))
            entries.append({
                "source": source, "outcome": "never-captured",
                "evidence_key": blob["key"], "version_id": blob["version_id"],
                "sha256": blob["sha256"], "identity": VERIFIER,
                "captured_at": (NOW - dt.timedelta(hours=2)).isoformat(),
                "interval_start": (NOW - dt.timedelta(hours=3)).isoformat(),
                "interval_end": (NOW - dt.timedelta(hours=2)).isoformat(),
                "coverage": "partial", "discard_reason": "never-captured"})
        verifier = {
            "subject": VERIFIER, "key_id": "verifier-test-1",
            "fingerprint": self.verifier_signer.fingerprint,
            "signed_at": NOW.isoformat(), "signature_b64": ""}
        unsigned = {
            "schema": recovery.BASELINE_DECISION_SCHEMA_V2,
            "correlation_id": OLD_CID, "generation": 15,
            "latch_version_id": self.old["version_id"],
            "latch_etag": self.old["etag"],
            "latch_sha256": hashlib.sha256(
                requests._canonical(self.old["row"])).hexdigest(),
            "decision": "irreconstructible",
            "historical_fields_missing": [
                "baseline-backup", "baseline-current-target",
                "baseline-journal"],
            "source_entries": entries,
            "source_inventory_sha256":
                recovery.baseline_source_inventory_sha256(entries),
            "send_command_at": send_at, "verifier": verifier,
            "owner_decision": {
                "subject": OWNER, "decision": "irreconstructible",
                "decided_at": NOW.isoformat(),
                "c15_ref": {
                    "key": latch.CLOSEOUT_PREFIX + OLD_CID + ".json",
                    "version_id": None, "sha256": None}},
            "created_at": NOW.isoformat(), "execution_authorized": False}
        message = dual.signing_message(
            role="verifier", purpose=recovery.BASELINE_VERIFIER_PURPOSE,
            payload_sha256=recovery.baseline_verifier_payload_sha256(unsigned))
        verifier = dict(verifier, signature_b64=base64.b64encode(
            self.verifier_signer.private.sign(message)).decode())
        row = recovery.build_baseline_decision_v2(
            claim=self.old,
            historical_fields_missing=unsigned["historical_fields_missing"],
            source_entries=entries, verifier=verifier,
            owner_decision=unsigned["owner_decision"],
            send_command_at=send_at, now=NOW)
        row.update(changes)
        return row

    def _current_fence(self):
        if self._fence_rows:
            return {
                domain: {key: row[key] for key in (
                    "closed_by", "session_arn", "policy_fingerprint",
                    "evidence_sha256")}
                for domain, row in (("control", self._fence_rows[0]),
                                    ("host", self._fence_rows[1]))}
        return {
            "control": {"closed_by": OBS_CONTROL,
                        "session_arn": SESSION_CONTROL_ARN,
                        "policy_fingerprint": "a" * 64,
                        "evidence_sha256": "b" * 64},
            "host": {"closed_by": OBS_CONTROL,
                     "session_arn": SESSION_HOST_ARN,
                     "policy_fingerprint": "c" * 64,
                     "evidence_sha256": "d" * 64}}

    def _fence_row(self, domain, session_arn, epoch=1):
        # MEDIO-1: closed_by/policy_fingerprint are inside the signed
        # payload, matching the fence row built below from the same values.
        policy_fp = hashlib.sha256(requests._canonical({
            "domain": domain, "epoch": epoch,
            "session_arn": session_arn})).hexdigest()
        payload = {"domain": domain, "epoch": epoch,
                   "closed": True, "drained": True,
                   "closed_by": self.observer_signer.signer_id,
                   "policy_fingerprint": policy_fp}
        unsigned = observer.build_observation(
            session_arn=session_arn, request_id="req-%s-fence-1" % domain,
            captured_at=NOW, payload=payload,
            subject=self.observer_signer.signer_id,
            key_id=self.observer_signer.key_id,
            fingerprint=self.observer_signer.fingerprint, signature_b64="")
        message = dual.signing_message(
            role="observer", purpose=observer.PURPOSE,
            payload_sha256=observer.payload_sha256(unsigned))
        signed = observer.build_observation(
            session_arn=session_arn, request_id="req-%s-fence-1" % domain,
            captured_at=NOW, payload=payload,
            subject=self.observer_signer.signer_id,
            key_id=self.observer_signer.key_id,
            fingerprint=self.observer_signer.fingerprint,
            signature_b64=base64.b64encode(
                self.observer_signer.private.sign(message)).decode())
        blob = self.dossier.put_evidence(OLD_CID, requests._canonical(signed))
        return coordinator.build_fence(
            domain=domain, epoch=epoch,
            closed_by=self.observer_signer.signer_id,
            session_arn=session_arn,
            policy_fingerprint=policy_fp,
            evidence_sha256=blob["sha256"], now=NOW)

    def current_evidence(self, **changes):
        row = {
            "schema": recovery.CURRENT_EVIDENCE_SCHEMA,
            "latch": {"generation": 15, "phase": "command-recorded",
                      "correlation_id": OLD_CID, "command_id": OLD_CMD,
                      "etag_pinned": True, "generation_current": True,
                      "clock_regressed": False},
            "ssm": {"readable": True, "status": "failed", "response_code": 2,
                    "command_id": OLD_CMD, "instance_id": ledger.PROD_NODE,
                    "document": ledger.PROD_DOCUMENT, "document_version": "2",
                    "plugin": "installProdRelease"},
            "host": {"state": "observed", "identity_pinned": True,
                     "boot_id_sha256": "c" * 64,
                     "current_target": PREV_TARGET,
                     "expected_current_target": PREV_TARGET,
                     "current_verified": True, "journal_state": "succeeded",
                     "journal_target": PREV_TARGET,
                     "expected_journal_state": "succeeded",
                     "expected_journal_target": PREV_TARGET,
                     "journal_verified": True, "staging_target_count": 0,
                     "staging_verified": False, "policy_sha256": "f" * 64,
                     "expected_policy_sha256": "f" * 64, "lock_verified": True,
                     "markers_absent": True, "lease_clear": True,
                     "backup_verified": True, "restore_pending": False,
                     "timers_clear": True, "mounts_verified": True,
                     "runtime_verified": True},
            "fence": self._current_fence(),
            "time_anchors": {
                "latch_updated_at": self.old["row"]["updated_at"],
                "send_command_at": self.old["row"]["updated_at"],
                "latch_s3_last_modified_at": self.old["row"]["updated_at"]},
            "receipt_absence": {"present": False, "proven": True},
            "closeout_absence": {"present": False, "proven": True},
            "ledger": "gen14-last-success-verified",
            "t_corte": NOW.isoformat(),
            "challenge": self._fence_challenge or OLD_CID}
        for key, value in changes.items():
            if type(value) is dict and type(row.get(key)) is dict \
                    and key in ("host", "ssm", "latch", "fence",
                                "receipt_absence", "closeout_absence"):
                row[key] = dict(row[key], **value)
            else:
                row[key] = value
        return row

    def manifest_entry(self, source, evaluation, challenge=None):
        if challenge is None:
            challenge = self._fence_challenge or OLD_CID
        self._entry_seq += 1
        blob = self.dossier.put_evidence(
            OLD_CID, requests._canonical(
                {"source": source, "evaluation": evaluation,
                 "seq": self._entry_seq}))
        return {"key": blob["key"], "version_id": blob["version_id"],
                "sha256": blob["sha256"], "size": blob["size"],
                "source": source, "identity": OLD_CID,
                "captured_at": NOW.isoformat(), "challenge": challenge,
                "evaluation": evaluation}

    def cut_entries(self):
        return [self.manifest_entry(source, "pass")
                for source in sorted(recovery.CURRENT_SOURCES)]

    def revalidation_entries(self):
        return [self.manifest_entry(source, "pass", challenge=CHALLENGE16)
                for source in sorted(recovery.STAGING_DELTA_SOURCES)]

    def revalidation_manifest(self, entries=None):
        return recovery.build_extraordinary_manifest(
            OLD_CID, epoch=1, kind="revalidation",
            entries=entries if entries is not None else self.revalidation_entries(),
            now=NOW)

    # -- flow ------------------------------------------------------------------

    def authorization(self, epoch=1):
        unsigned = coordinator.build_authorization(
            owner_id=OWNER, epoch=epoch, now=NOW,
            clock_anchor_source="cloudtrail-sendcommand",
            clock_anchor_request_id="req-clock-anchor-1",
            clock_anchor_digest=CLOCK_ANCHOR_DIGEST,
            clock_anchor_observed_at=(NOW - dt.timedelta(hours=1)).isoformat(),
            coi={"requester_id": OWNER,
                 "custodian_ids": [COI_CUSTODIAN],
                 "implementer_ids": [COI_IMPLEMENTER],
                 "reviewer_ids": [COI_REVIEWER]},
            key_id="owner-test-1", fingerprint=self.owner_signer.fingerprint,
            signature_b64="", signed_at=NOW)
        message = dual.signing_message(
            role="owner", purpose=coordinator.CLAIM_PURPOSE,
            payload_sha256=coordinator.claim_payload_sha256(unsigned, self.old))
        row = dict(unsigned, owner_signature=dict(
            unsigned["owner_signature"],
            signature_b64=base64.b64encode(
                self.owner_signer.private.sign(message)).decode()))
        return coordinator.validate_authorization(row)

    def claim_and_fence(self):
        pin = self.coord.claim(self.old, exclusion_epoch=1,
                               reason="owner-requested",
                               authorization=self.authorization(1), now=NOW)
        rows = (self._fence_row("control", SESSION_CONTROL_ARN),
                self._fence_row("host", SESSION_HOST_ARN))
        self._fence_rows = rows
        fenced = self.coord.fence(
            pin, command={"command_id": OLD_CMD, "status": "failed"},
            control=rows[0], host=rows[1], now=NOW)
        self._fence_challenge = fenced["challenge"]
        return pin

    def verify_current(self, pin, *, evidence=None, baseline=None, entries=None,
                       verifier_id=VERIFIER):
        return self.coord.verify_current_state(
            pin, baseline_decision=baseline or self.baseline_decision(),
            current_evidence=evidence or self.current_evidence(),
            entries=entries if entries is not None else self.cut_entries(),
            verifier_id=verifier_id, now=NOW)

    def closeout_payload(self, *, manifest_key, manifest_version, manifest_sha,
                         baseline=None, evidence=None):
        baseline = baseline or self.baseline_decision()
        evidence = evidence or self.current_evidence()
        decision = recovery.evaluate_current_state(evidence)
        return {
            "schema": latch.EXTRA_CLOSEOUT_SCHEMA, "outcome": latch.EXTRA_OUTCOME,
            "attempt_status": latch.EXTRA_ATTEMPT_STATUS,
            "evidence_status": latch.EXTRA_EVIDENCE_STATUS,
            "historical_no_effect": latch.EXTRA_HISTORICAL_NO_EFFECT,
            "correlation_id": OLD_CID, "generation": 15, "command_id": OLD_CMD,
            "latch_version_id": self.old["version_id"],
            "latch_etag": self.old["etag"],
            "latch_sha256": hashlib.sha256(
                requests._canonical(self.old["row"])).hexdigest(),
            "manifest_key": manifest_key,
            "manifest_version_id": manifest_version,
            "manifest_sha256": manifest_sha,
            "baseline_decision_sha256": hashlib.sha256(
                requests._canonical(baseline)).hexdigest(),
            "current_evidence_sha256": decision["evidence_sha256"],
            "current_decision_sha256": hashlib.sha256(
                requests._canonical(decision)).hexdigest(),
            "ssm_status": evidence["ssm"]["status"],
            "ssm_response_code": evidence["ssm"]["response_code"],
            "verifier_id": VERIFIER, "verifier_key_id": "verifier-test-1",
            "verifier_fingerprint": self.verifier_signer.fingerprint,
            "verifier_signature_b64": "",
            "owner_id": OWNER, "owner_key_id": "owner-test-1",
            "owner_fingerprint": self.owner_signer.fingerprint,
            "owner_signature_b64": "",
            "exclusion_epoch": 1, "t_corte": evidence["t_corte"],
            "failure_reason": "baseline-irreconstructible",
            "closed_at": NOW.isoformat(), "execution_authorized": False}

    def close_approvals(self, verified):
        key = recovery.extra_manifest_key(OLD_CID, verified["manifest_sha256"])
        slot = self.dossier.read_slot(key)
        payload = self.closeout_payload(
            manifest_key=key, manifest_version=slot["version_id"],
            manifest_sha=verified["manifest_sha256"])
        digest = dual.payload_sha256(latch.extraordinary_closeout_payload(payload))
        return (self.owner_signer.approve(
                    payload, dual.PURPOSE_CLOSEOUT_OWNER, payload_sha256=digest),
                self.verifier_signer.approve(
                    payload, dual.PURPOSE_CLOSEOUT_VERIFIER, payload_sha256=digest))

    def close_case(self, pin, verified, *, owner_approval=None,
                   verifier_approval=None):
        if owner_approval is None or verifier_approval is None:
            made_owner, made_verifier = self.close_approvals(verified)
            owner_approval = owner_approval or made_owner
            verifier_approval = verifier_approval or made_verifier
        return self.coord.close_insufficient_evidence(
            pin, owner_approval=owner_approval,
            verifier_approval=verifier_approval,
            failure_reason="baseline-irreconstructible", now=NOW)

    def successor_intake(self, sha=NEW_SHA, artifact_id=10):
        row = requests.reservation(
            {"sha": sha, "target": "production", "ci_run": 6, "ci_attempt": 1,
             "publisher_run": 8, "publisher_attempt": 1,
             "artifact_id": artifact_id, "github_digest": "sha256:" + "e" * 64},
            OWNER, NOW)
        raw = requests._canonical(row)
        obj = self.client.seed(
            requests.PREFIX + row["correlation_id"] + ".json", raw)
        return row, {"version_id": obj["VersionId"],
                     "request_sha256": hashlib.sha256(raw).hexdigest()}

    def reservation(self, closed, *, sha=NEW_SHA, artifact_id=10, nonce=NONCE16,
                    challenge=CHALLENGE16, run_id=202):
        intake, pins = self.successor_intake(sha=sha, artifact_id=artifact_id)
        closed_row = {k: v for k, v in closed.items() if k != "version_id"}
        row = {
            "schema": recovery.RESERVATION_SCHEMA,
            "purpose": recovery.RESERVATION_PURPOSE,
            "account": requests.ACCOUNT, "region": "us-east-1",
            "target": "production", "host_name": recovery.PROD_HOST_NAME,
            "host_node": ledger.PROD_NODE, "predecessor_generation": 15,
            "predecessor_correlation_id": OLD_CID,
            "predecessor_command_id": OLD_CMD,
            "predecessor_latch_version_id": self.old["version_id"],
            "predecessor_latch_etag": self.old["etag"],
            "predecessor_latch_sha256": hashlib.sha256(
                requests._canonical(self.old["row"])).hexdigest(),
            "closeout_version_id": closed["version_id"],
            "closeout_sha256": hashlib.sha256(
                requests._canonical(closed_row)).hexdigest(),
            "baseline_decision_sha256": closed["baseline_decision_sha256"],
            "cut_manifest_sha256": closed["manifest_sha256"],
            "current_evidence_sha256": closed["current_evidence_sha256"],
            "current_decision_sha256": closed["current_decision_sha256"],
            "revalidation_manifest_sha256": hashlib.sha256(requests._canonical(
                self._revalidation)).hexdigest(),
            "exclusion_epoch": 1, "challenge": challenge,
            "window_start": (NOW - dt.timedelta(hours=1)).isoformat(),
            "window_end": (NOW + dt.timedelta(hours=1)).isoformat(),
            "successor_correlation_id": intake["correlation_id"],
            "successor_run_id": run_id, "successor_run_attempt": 1,
            "successor_nonce": nonce, "successor_artifact_id": artifact_id,
            "predecessor_artifact_id": 9,
            "intake_version_id": pins["version_id"],
            "intake_request_sha256": pins["request_sha256"],
            "preflight_sha256": admission_preflight(sha, NOW)["preflight_sha256"],
            "transport": "ssm", "alerts": "none", "execution_authorized": False}
        return row, intake, pins

    def reserve_approvals(self, row):
        return (self.owner_signer.approve(row, dual.PURPOSE_RESERVE_OWNER),
                self.verifier_signer.approve(row, dual.PURPOSE_RESERVE_VERIFIER))

    def grant(self, pin, closed, *, row=None, owner=None, verifier=None,
              revalidation=None):
        if row is None:
            self._revalidation = revalidation or self.revalidation_manifest()
            row, intake, pins = self.reservation(closed)
            # Dispatcher-side CSPRNG mint before signing: the template
            # nonce is replaced and a mint blob is recorded in the dossier.
            row = self.coord.prepare_extraordinary_reservation(
                pin, reservation=row, now=NOW)
        else:
            # The caller built ``row`` against ``self._revalidation`` (via
            # reservation()); keep that exact manifest unless overridden.
            intake, pins = None, None
            if revalidation is not None:
                self._revalidation = revalidation
            elif not hasattr(self, "_revalidation"):
                self._revalidation = self.revalidation_manifest()
        owner_approval, verifier_approval = (owner, verifier) \
            if owner is not None else self.reserve_approvals(row)
        granted = self.coord.grant_extraordinary_reservation(
            pin, reservation=row, owner_approval=owner_approval,
            verifier_approval=verifier_approval,
            revalidation_manifest=self._revalidation, now=NOW)
        return granted, row, intake, pins

    def full_closed_case(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        released = self.close_case(pin, verified)
        closed = self.store.read_closeout(OLD_CID)
        return pin, verified, released, closed

    def full_granted_case(self, **changes):
        pin, _verified, _released, closed = self.full_closed_case()
        granted, row, intake, pins = self.grant(pin, closed, **changes) \
            if changes else self.grant(pin, closed)
        return pin, closed, granted, row, intake, pins

    def deliver(self, pin, intake_pins, *, run_id=202, run_attempt=1, now=NOW,
                alert="none", preflight=None, sha=NEW_SHA):
        return self.coord.deliver_extraordinary_successor(
            pin, dispatcher=self.dispatcher,
            correlation_id=intake_pins[0]["correlation_id"],
            version_id=intake_pins[1]["version_id"],
            request_sha256=intake_pins[1]["request_sha256"],
            run_id=run_id, run_attempt=run_attempt, now=now, alert=alert,
            preflight=preflight or admission_preflight(sha, NOW))

    def latch_puts(self):
        return [put for put in self.client.puts if put["Key"] == latch.KEY]

    def put_count(self):
        return self.client.counts.get("put_object", 0)


class ExtraordinaryFlowTests(ExtraordinaryHarness):
    def test_full_succession_reserves_gen16_and_preserves_gen15(self):
        pin, closed, granted, row, intake, pins = self.full_granted_case()
        l15_before = self.client.get_object(
            Bucket=requests.BUCKET, Key=latch.KEY,
            VersionId=self.old["version_id"])["Body"].read()
        result = self.deliver(pin, (intake, pins))
        self.assertEqual(result["state"], "successor-reserved")
        self.assertEqual(result["generation"], 16)
        self.assertEqual(result["correlation_id"], intake["correlation_id"])
        self.assertEqual(result["nonce"], row["successor_nonce"])
        self.assertNotEqual(result["nonce"], NONCE16)  # minted, not templated
        self.assertFalse(result["execution_authorized"])
        successor = self.store.inspect()
        self.assertEqual(successor["row"]["phase"], "reserved")
        self.assertIsNone(successor["row"]["command_id"])
        self.assertEqual(successor["row"]["run_attempt"], 1)
        # Exactly one latch CAS: If-Match on the exact L15 ETag, never
        # If-None-Match, never a generation other than 16.
        puts = self.latch_puts()
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0].get("IfMatch"), self.old["etag"])
        self.assertNotIn("IfNoneMatch", puts[0])
        body = json.loads(puts[0]["Body"])
        self.assertEqual(body["generation"], 16)
        self.assertEqual(body["nonce"], row["successor_nonce"])
        # Gen15 remains byte-for-byte readable by its VersionId; its
        # admission history is untouched and no success ledger exists.
        l15_after = self.client.get_object(
            Bucket=requests.BUCKET, Key=latch.KEY,
            VersionId=self.old["version_id"])["Body"].read()
        self.assertEqual(l15_before, l15_after)
        self.assertEqual(
            self.client.current(latch.HISTORY_PREFIX + OLD_CID + ".json")["raw"],
            self.history_raw)
        self.assertNotIn(ledger.STORAGE_KEY, self.client.versions)
        # CID16 admission is v2 (preflight-bearing), create-only.
        history_put = [p for p in self.client.puts
                       if p["Key"].startswith(latch.HISTORY_PREFIX + intake["correlation_id"])][0]
        self.assertEqual(history_put.get("IfNoneMatch"), "*")
        admission = json.loads(history_put["Body"])
        self.assertEqual(admission["schema"], latch.HISTORY_SCHEMA_V2)
        self.assertIn("preflight", admission)
        # Closeout shape: third outcome discrimination, no success/interval.
        self.assertEqual(closed["schema"], latch.EXTRA_CLOSEOUT_SCHEMA)
        self.assertEqual(closed["outcome"], "failed-insufficient-evidence")
        self.assertEqual(closed["attempt_status"], "FAILED")
        self.assertEqual(closed["evidence_status"], "INSUFFICIENT")
        self.assertEqual(closed["historical_no_effect"], "not-established")
        self.assertEqual(set(closed) - {"version_id"}, latch.EXTRA_CLOSEOUT_FIELDS)
        for forbidden in ("receipt_version", "receipt_sha256", "admission_sha256",
                          "interval_start", "interval_end"):
            self.assertNotIn(forbidden, closed)
        self.assertNotEqual(closed["manifest_key"],
                            recovery.manifest_key(OLD_CID))
        self.assertEqual(self.coord.state()["grant"], "none")  # consumed
        self.assertEqual(self.coord.state()["state"], "extraordinary-reserved")

    def test_same_sha_new_artifact_is_a_distinct_successor(self):
        pin, _v, _r, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        row, intake, pins = self.reservation(closed, sha=OLD_SHA, artifact_id=11)
        row = self.coord.prepare_extraordinary_reservation(
            pin, reservation=row, now=NOW)
        granted = self.coord.grant_extraordinary_reservation(
            pin, reservation=row,
            owner_approval=self.reserve_approvals(row)[0],
            verifier_approval=self.reserve_approvals(row)[1],
            revalidation_manifest=self._revalidation, now=NOW)
        result = self.deliver(pin, (intake, pins), sha=OLD_SHA)
        self.assertEqual(result["generation"], 16)
        self.assertNotEqual(intake["correlation_id"], OLD_CID)

    def test_closeout_rerun_is_idempotent_and_conflict_blocks(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        released = self.close_case(pin, verified)
        self.assertEqual(released["state"], "released-after-insufficient-evidence")
        ordinal = self.coord.state()["ordinal"]
        owner_row, verifier_row = self.close_approvals(verified)
        again = self.coord.close_insufficient_evidence(
            pin, owner_approval=owner_row, verifier_approval=verifier_row,
            failure_reason="baseline-irreconstructible", now=NOW)
        self.assertTrue(again.get("idempotent"))
        self.assertEqual(self.coord.state()["ordinal"], ordinal)
        keys = [k for k in self.client.versions
                if k == latch.CLOSEOUT_PREFIX + OLD_CID + ".json"]
        self.assertEqual(len(self.client.versions[keys[0]]), 1)

    def test_validator_rejects_success_fields_and_legacy_reader(self):
        _pin, _v, _r, closed = self.full_closed_case()
        row = {k: v for k, v in closed.items() if k != "version_id"}
        for changes in ({"receipt_version": "x"},
                        {"interval_start": NOW.isoformat()},
                        {"outcome": "succeeded-verified"},
                        {"historical_no_effect": "proven-no-effect"},
                        {"execution_authorized": True},
                        {"verifier_id": row["owner_id"]},
                        {"verifier_signature_b64": "a" * 64},
                        {"attempt_status": "SUCCEEDED"}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(
                        latch.Blocked, re.escape("closeout-invalid")):
                    latch._validate_extraordinary_closeout(dict(row, **changes))
        # A reader that only knows succeeded-verified v1 rejects by schema.
        with self.assertRaisesRegex(latch.Blocked, re.escape("closeout-invalid")):
            latch._validate_closeout(row)
        with self.assertRaises(ValueError):
            ledger.closeout_entry(
                sha=OLD_SHA, correlation_id=OLD_CID, generation=15,
                command_id=OLD_CMD, receipt_version="v1",
                receipt_sha256="e" * 64, admission_sha256="f" * 64,
                closed_at=NOW.isoformat(), outcome=latch.EXTRA_OUTCOME)


class ExtraordinaryNegativeTests(ExtraordinaryHarness):
    def test_current_evidence_one_fact_off_matrix_blocks(self):
        base = self.current_evidence()

        def changed(**kw):
            row = copy.deepcopy(base)
            for key, value in kw.items():
                if key in row and type(row[key]) is dict and type(value) is dict:
                    row[key].update(value)
                else:
                    row[key] = value
            return row

        cases = {
            "baseline-as-extra-field": (dict(base, baseline_current_target=PREV_TARGET),
                                        "recovery-invalid", "evidence-invalid"),
            "ssm-success": (changed(ssm={"status": "success", "response_code": 0}),
                            "recovery-conflict", "ssm-success"),
            "ssm-pending": (changed(ssm={"status": "pending", "response_code": None}),
                            "recovery-active", "pending"),
            "ssm-unknown-green-run": (changed(ssm={"status": "unknown", "response_code": None}),
                                       "recovery-unavailable", "ssm-read-failed"),
            "journal-succeeded-mounts-differ": (changed(host={"mounts_verified": False}),
                                                  "recovery-uncertain", "mounts-mismatch"),
            "journal-target-mismatch": (changed(host={"journal_target": "/srv/bakata/releases/other"}),
                                         "recovery-uncertain", "journal-transaction"),
            "restore-pending": (changed(host={"restore_pending": True}),
                                "recovery-uncertain", "restore-pending"),
            "backup-unpinned": (changed(host={"backup_verified": False}),
                                "recovery-uncertain", "backup-unverified"),
            "policy-unpinned": (changed(host={"policy_sha256": None}),
                                "recovery-uncertain", "policy-changed"),
            "staging-present": (changed(host={"staging_target_count": 1,
                                              "staging_verified": True}),
                                "recovery-uncertain", "release-present"),
            "staging-two": (changed(host={"staging_target_count": 2}),
                            "recovery-uncertain", "release-ambiguous"),
            "receipt-present": (changed(receipt_absence={"present": True}),
                                "recovery-conflict", "receipt-present"),
            "receipt-unproven": (changed(receipt_absence={"proven": False}),
                                 "recovery-unavailable", "receipt-read-failed"),
            "ledger-gen15-success": (changed(ledger="gen15-success-present"),
                                     "recovery-conflict", "ledger-success"),
            "fence-incomplete": (changed(fence={"host": dict(
                base["fence"]["host"], evidence_sha256="0" * 64)}),
                                 "recovery-uncertain", "fence-incomplete"),
            "timers-active": (changed(host={"timers_clear": False}),
                              "recovery-uncertain", "timers-active"),
            "current-changed": (changed(host={"current_target": "/srv/bakata/releases/zzz"}),
                                "recovery-uncertain", "current-changed"),
        }
        for name, (evidence, reason, detail) in cases.items():
            with self.subTest(name=name):
                decision = recovery.evaluate_current_state(evidence)
                self.assertEqual(decision["decision"], "block")
                self.assertEqual(decision["reason"], reason)
                self.assertEqual(decision["detail"], detail)
                self.assertFalse(decision["execution_authorized"])
        # The ordinary PNE evaluator never releases on current evidence.
        self.assertEqual(recovery.evaluate(base)["decision"], "block")

    def test_verify_current_blocks_without_orphan_events(self):
        pin = self.claim_and_fence()
        ordinal = self.coord.state()["ordinal"]
        bad = self.current_evidence(host={"restore_pending": True})
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-uncertain:restore-pending")):
            self.verify_current(pin, evidence=bad)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-invalid:evidence-invalid")):
            self.verify_current(
                pin, baseline=self.baseline_decision(
                    source_entries=[]))
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-invalid:evidence-invalid")):
            self.verify_current(pin, entries=self.cut_entries()[:-1])
        self.assertEqual(self.coord.state()["ordinal"], ordinal)

    def test_pne_pin_and_ordinary_reserve_do_not_unlock_extraordinary(self):
        pin, _closed, _granted, _row, intake, pins = self.full_granted_case()
        puts_before = self.put_count()
        with self.assertRaisesRegex(latch.Blocked, re.escape("target-held")):
            self.dispatcher.reserve(
                intake["correlation_id"], version_id=pins["version_id"],
                request_sha256=pins["request_sha256"], run_id=202,
                run_attempt=1, now=NOW, preflight=admission_preflight(NEW_SHA, NOW),
                recovery_pin=pin, recovery_dossier=self.dossier)
        with self.assertRaisesRegex(latch.Blocked, re.escape("target-held")):
            self.dispatcher.reserve(
                intake["correlation_id"], version_id=pins["version_id"],
                request_sha256=pins["request_sha256"], run_id=202,
                run_attempt=1, now=NOW, preflight=admission_preflight(NEW_SHA, NOW))
        self.assertEqual(self.put_count(), puts_before)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_grant_rejects_tampered_single_and_same_person_approvals(self):
        pin, _v, _r, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        row, _intake, _pins = self.reservation(closed)
        owner_row, verifier_row = self.reserve_approvals(row)
        attempts = [
            ("one-signature", row, owner_row, owner_row),
            ("opaque-hex", row, dict(owner_row, signature_b64="b" * 64), verifier_row),
        ]
        for name, candidate, owner_approval, verifier_approval in attempts:
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                        latch.Blocked,
                        re.escape("recovery-unauthorized:authorization-mismatch")):
                    self.grant(pin, closed, row=candidate, owner=owner_approval,
                               verifier=verifier_approval)
        tampered = dict(row, successor_correlation_id="7" * 64)
        with self.subTest(name="altered-cid-after-signing"):
            with self.assertRaisesRegex(
                    latch.Blocked,
                    re.escape("recovery-unauthorized:authorization-mismatch")):
                self.grant(pin, closed, row=tampered, owner=owner_row,
                           verifier=verifier_row)
        changed_cases = {
            "altered-host": ({"host_node": "i-0123456789abcdef0"},
                             "recovery-invalid:evidence-invalid"),
            "altered-epoch": ({"exclusion_epoch": 2},
                              "recovery-unauthorized:authorization-mismatch"),
            "altered-challenge": ({"challenge": "f" * 64},
                                  "recovery-invalid:evidence-invalid"),
            "same-artifact": ({"successor_artifact_id": 9},
                              "recovery-invalid:evidence-invalid"),
            "old-nonce": ({"successor_nonce": OLD_NONCE},
                          "recovery-unauthorized:authorization-mismatch"),
            "generation-skip": ({"predecessor_generation": 14},
                                "recovery-invalid:evidence-invalid"),
        }
        for name, (changes, reason) in changed_cases.items():
            with self.subTest(name=name):
                candidate = dict(row, **changes)
                approvals = self.reserve_approvals(candidate)
                with self.assertRaisesRegex(latch.Blocked, re.escape(reason)):
                    self.grant(pin, closed, row=candidate, owner=approvals[0],
                               verifier=approvals[1])
        with self.subTest(name="approval-signed-before-window"):
            stale_owner = self.owner_signer.approve(
                row, dual.PURPOSE_RESERVE_OWNER,
                signed_at=NOW - dt.timedelta(hours=2))
            with self.assertRaisesRegex(
                    latch.Blocked,
                    re.escape("recovery-unauthorized:authorization-mismatch")):
                self.grant(pin, closed, row=row, owner=stale_owner,
                           verifier=verifier_row)
        # Nothing was granted by any failed attempt.
        self.assertEqual(self.coord.state()["state"],
                         "released-after-insufficient-evidence")

    def test_closeout_slot_competition_and_tombstone_block(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        # A competing succeeded-verified closeout occupies the slot first.
        success_row = {
            "schema": latch.CLOSEOUT_SCHEMA, "correlation_id": OLD_CID,
            "generation": 15, "command_id": OLD_CMD,
            "receipt_version": "receipt-v1", "receipt_sha256": "e" * 64,
            "admission_sha256": "f" * 64, "outcome": "succeeded-verified",
            "closed_at": NOW.isoformat(), "execution_authorized": False}
        self.client.seed(latch.CLOSEOUT_PREFIX + OLD_CID + ".json",
                         requests._canonical(success_row))
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-conflict:closeout-present")):
            self.close_case(pin, verified)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_closeout_approval_before_t_corte_is_stale(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        key = recovery.extra_manifest_key(OLD_CID, verified["manifest_sha256"])
        slot = self.dossier.read_slot(key)
        payload = self.closeout_payload(
            manifest_key=key, manifest_version=slot["version_id"],
            manifest_sha=verified["manifest_sha256"])
        digest = dual.payload_sha256(latch.extraordinary_closeout_payload(payload))
        stale_owner = self.owner_signer.approve(
            payload, dual.PURPOSE_CLOSEOUT_OWNER, payload_sha256=digest,
            signed_at=NOW - dt.timedelta(hours=1))
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-closeout-unverified")):
            self.close_case(pin, verified, owner_approval=stale_owner)
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-evidence-verified")
        released = self.close_case(pin, verified)
        self.assertEqual(released["state"],
                         "released-after-insufficient-evidence")

    def test_read_closeout_absence_requires_complete_listing(self):
        self.client.list_fail = True
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("closeout-unverified")):
            self.store.read_closeout("3" * 64)
        self.client.list_fail = False
        original = self.client.list_object_versions
        self.client.list_object_versions = lambda **kw: dict(
            original(**kw), IsTruncated=True)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("closeout-unverified")):
            self.store.read_closeout("3" * 64)
        self.client.list_object_versions = original
        self.assertIsNone(self.store.read_closeout("3" * 64))

    def test_double_recoverer_and_double_grant(self):
        pin, closed, granted, row, intake, pins = self.full_granted_case()
        ordinal = self.coord.state()["ordinal"]
        owner_row, verifier_row = self.reserve_approvals(row)
        again = self.grant(pin, closed, row=row, owner=owner_row,
                           verifier=verifier_row)
        self.assertTrue(again[0].get("idempotent"))
        self.assertEqual(self.coord.state()["ordinal"], ordinal)
        other = dict(row, successor_nonce="7" * 64)
        approvals = self.reserve_approvals(other)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-conflict:closeout-present")):
            self.grant(pin, closed, row=other, owner=approvals[0],
                       verifier=approvals[1])
        # Double delivery never creates a second latch version.
        first = self.deliver(pin, (intake, pins))
        latch_puts = len(self.latch_puts())
        second = self.deliver(pin, (intake, pins))
        self.assertEqual(second["version_id"], first["version_id"])
        self.assertEqual(len(self.latch_puts()), latch_puts)
        # Replay of the consumed successor / Gen15 identity is blocked.
        with self.assertRaisesRegex(latch.Blocked, re.escape("target-held")):
            self.dispatcher.reserve(
                intake["correlation_id"], version_id=pins["version_id"],
                request_sha256=pins["request_sha256"], run_id=303,
                run_attempt=1, now=NOW,
                preflight=admission_preflight(NEW_SHA, NOW))

    def test_stop_concurrent_revokes_grant_before_cas(self):
        pin, _closed, _granted, _row, intake, pins = self.full_granted_case()
        self.coord.block(pin, reason="stop-signalled", detail="operator-stop",
                         evidence=["a" * 64], now=NOW)
        puts_before = self.put_count()
        with self.assertRaisesRegex(
                latch.Blocked,
                re.escape("recovery-unauthorized:authorization-missing")):
            self.deliver(pin, (intake, pins))
        self.assertEqual(self.put_count(), puts_before)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_stale_etag_and_wrong_run_never_admit(self):
        pin, closed, _granted, row, intake, pins = self.full_granted_case()
        stale = dict(self.old, etag='"' + "0" * 32 + '"')
        with self.assertRaisesRegex(
                latch.Blocked,
                re.escape("recovery-stale:latch-etag-changed")):
            self.coord.require_extraordinary_successor(
                pin, predecessor=stale, closeout=closed,
                reservation_pin={"version_id": "x", "sha256": "a" * 64},
                successor_correlation_id=intake["correlation_id"],
                run_id=202, run_attempt=1,
                intake_version_id=pins["version_id"],
                intake_request_sha256=pins["request_sha256"],
                preflight=admission_preflight(NEW_SHA, NOW), now=NOW)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, pins), run_attempt=2)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, {"version_id": "tampered",
                                        "request_sha256": pins["request_sha256"]}))
        # Failed deliveries before admission leave the grant unconsumed.
        self.assertEqual(self.coord.state()["grant"],
                         coordinator.GRANT_EXTRAORDINARY)
        result = self.deliver(pin, (intake, pins))
        self.assertEqual(result["generation"], 16)

    def test_window_expiry_prevents_use_without_freeing(self):
        pin, _closed, _granted, _row, intake, pins = self.full_granted_case()
        late = NOW + dt.timedelta(hours=2)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, pins), now=late,
                         preflight=admission_preflight(NEW_SHA, late))
        self.assertEqual(self.coord.state()["grant"],
                         coordinator.GRANT_EXTRAORDINARY)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)


    # -- review negatives: tombstone, inverse exclusion, challenge, nonce, owner

    def _reserve_extraordinary(self, pin, intake, pins):
        return self.dispatcher.reserve(
            intake["correlation_id"], version_id=pins["version_id"],
            request_sha256=pins["request_sha256"], run_id=202,
            run_attempt=1, now=NOW,
            preflight=admission_preflight(NEW_SHA, NOW),
            extraordinary_reservation={
                "case_pin": pin,
                "reservation_pin": {"version_id": "v-extraordinary",
                                    "sha256": "a" * 64}},
            extraordinary_dossier=self.dossier,
            extraordinary_pinned_keys=self.pinned)

    def _success_closeout_row(self):
        return {
            "schema": latch.CLOSEOUT_SCHEMA, "correlation_id": OLD_CID,
            "generation": 15, "command_id": OLD_CMD,
            "receipt_version": "receipt-v1", "receipt_sha256": "e" * 64,
            "admission_sha256": "f" * 64, "outcome": "succeeded-verified",
            "closed_at": NOW.isoformat(), "execution_authorized": False}

    def test_closeout_tombstone_blocks_closeout_unverified(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        key = latch.CLOSEOUT_PREFIX + OLD_CID + ".json"
        marker = self.client.seed(key, b"{}")
        marker["DeleteMarker"] = True
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("closeout-unverified")):
            self.close_case(pin, verified)
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-evidence-verified")
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_closeout_suffix_key_blocks_closeout_unverified(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        key = latch.CLOSEOUT_PREFIX + OLD_CID + ".json"
        self.client.seed(key + ".suffix",
                         requests._canonical(self._success_closeout_row()))
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("closeout-unverified")):
            self.close_case(pin, verified)
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-evidence-verified")
        self.assertNotIn(key, self.client.versions)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_extraordinary_reserve_rejects_success_closeout(self):
        pin = self.claim_and_fence()
        self.client.seed(latch.CLOSEOUT_PREFIX + OLD_CID + ".json",
                         requests._canonical(self._success_closeout_row()))
        intake, pins = self.successor_intake()
        puts_before = self.put_count()
        with self.assertRaisesRegex(latch.Blocked, re.escape("target-held")):
            self._reserve_extraordinary(pin, intake, pins)
        self.assertEqual(self.put_count(), puts_before)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_extraordinary_reserve_rejects_pne_closeout(self):
        pin = self.claim_and_fence()
        failure_row = {
            "schema": latch.FAILURE_CLOSEOUT_SCHEMA,
            "outcome": latch.FAILURE_OUTCOME,
            "correlation_id": OLD_CID, "generation": 15,
            "command_id": OLD_CMD,
            "latch_version_id": self.old["version_id"],
            "latch_etag": self.old["etag"],
            "latch_sha256": hashlib.sha256(
                requests._canonical(self.old["row"])).hexdigest(),
            "manifest_key": (latch.RECOVERY_PREFIX + OLD_CID
                             + "/manifests/" + "a" * 64 + ".json"),
            "manifest_version_id": "v-pne-manifest",
            "manifest_sha256": "a" * 64, "decision_sha256": "b" * 64,
            "evidence_sha256": "c" * 64, "ssm_status": "failed",
            "ssm_response_code": 2, "verifier_id": VERIFIER,
            "verifier_attestation": "d" * 64, "owner_id": OWNER,
            "owner_attestation": "e" * 64, "exclusion_epoch": 1,
            "interval_start": (NOW - dt.timedelta(hours=1)).isoformat(),
            "interval_end": (NOW - dt.timedelta(minutes=30)).isoformat(),
            "failure_reason": "verified-no-effect",
            "closed_at": NOW.isoformat(), "execution_authorized": False}
        self.client.seed(latch.CLOSEOUT_PREFIX + OLD_CID + ".json",
                         requests._canonical(failure_row))
        intake, pins = self.successor_intake()
        puts_before = self.put_count()
        with self.assertRaisesRegex(latch.Blocked, re.escape("target-held")):
            self._reserve_extraordinary(pin, intake, pins)
        self.assertEqual(self.put_count(), puts_before)
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)

    def test_verify_current_requires_fence_challenge(self):
        pin = self.claim_and_fence()
        self.assertIsNotNone(self._fence_challenge)
        self.assertNotEqual(self._fence_challenge, OLD_CID)
        self.assertTrue(requests._matches(self._fence_challenge, requests.CID))
        for name, kwargs in {
            "legacy-cid-evidence": {"evidence": self.current_evidence(
                challenge=OLD_CID)},
            "other-evidence": {"evidence": self.current_evidence(
                challenge="f" * 64)},
            "legacy-cid-entries": {"entries": [
                self.manifest_entry(source, "pass", challenge=OLD_CID)
                for source in sorted(recovery.CURRENT_SOURCES)]},
        }.items():
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                        latch.Blocked,
                        re.escape("recovery-invalid:evidence-invalid")):
                    self.verify_current(pin, **kwargs)
        verified = self.verify_current(pin)
        self.assertEqual(verified["state"], "extraordinary-evidence-verified")

    def test_verify_current_idempotent_rejects_different_inputs(self):
        pin = self.claim_and_fence()
        baseline = self.baseline_decision()
        evidence = self.current_evidence()
        entries = self.cut_entries()
        verified = self.verify_current(
            pin, baseline=baseline, evidence=evidence, entries=entries)
        ordinal = self.coord.state()["ordinal"]
        again = self.verify_current(
            pin, baseline=baseline, evidence=evidence, entries=entries)
        self.assertTrue(again.get("idempotent"))
        self.assertEqual(again["manifest_sha256"],
                         verified["manifest_sha256"])
        self.assertEqual(self.coord.state()["ordinal"], ordinal)
        tampered = [
            {"evidence": self.current_evidence(
                host={"backup_verified": False})},
            {"entries": entries[:-1]},
            {"baseline": self.baseline_decision(
                verifier_id="33333333-3333-4333-8333-333333333333")},
            {"verifier_id": "33333333-3333-4333-8333-333333333333"},
        ]
        for kwargs in tampered:
            call = {"baseline": baseline, "evidence": evidence,
                    "entries": entries}
            call.update(kwargs)
            with self.assertRaisesRegex(
                    latch.Blocked,
                    re.escape("recovery-invalid:evidence-invalid")):
                self.verify_current(pin, **call)
        self.assertEqual(self.coord.state()["ordinal"], ordinal)

    def test_successor_nonce_is_minted_by_dispatcher_before_signing(self):
        pin, _v, _r, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        row, _intake, _pins = self.reservation(closed)
        with patch.object(latch.secrets, "token_hex",
                          return_value="e" * 64) as mint:
            prepared = self.coord.prepare_extraordinary_reservation(
                pin, reservation=row, now=NOW)
        mint.assert_called_once_with(32)
        self.assertEqual(prepared["successor_nonce"], "e" * 64)
        self.assertNotEqual(prepared["successor_nonce"],
                            row["successor_nonce"])
        # A validly dual-signed but approver-chosen nonce has no mint blob.
        rogue = dict(prepared, successor_nonce="d" * 64)
        rogue_owner, rogue_verifier = self.reserve_approvals(rogue)
        with self.assertRaisesRegex(
                latch.Blocked,
                re.escape("recovery-unauthorized:authorization-mismatch")):
            self.coord.grant_extraordinary_reservation(
                pin, reservation=rogue, owner_approval=rogue_owner,
                verifier_approval=rogue_verifier,
                revalidation_manifest=self._revalidation, now=NOW)
        owner_row, verifier_row = self.reserve_approvals(prepared)
        granted = self.coord.grant_extraordinary_reservation(
            pin, reservation=prepared, owner_approval=owner_row,
            verifier_approval=verifier_row,
            revalidation_manifest=self._revalidation, now=NOW)
        self.assertEqual(granted["state"],
                         "extraordinary-reservation-committed")

    def test_closeout_owner_must_match_claim_authorization(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        other = Signer("owner", OTHER_OWNER, "owner-test-2")
        self.pinned["owner"]["owner-test-2"] = other.pinned_entry()
        key = recovery.extra_manifest_key(OLD_CID, verified["manifest_sha256"])
        slot = self.dossier.read_slot(key)
        payload = self.closeout_payload(
            manifest_key=key, manifest_version=slot["version_id"],
            manifest_sha=verified["manifest_sha256"])
        digest = dual.payload_sha256(latch.extraordinary_closeout_payload(payload))
        rogue_owner = other.approve(
            payload, dual.PURPOSE_CLOSEOUT_OWNER, payload_sha256=digest)
        with self.assertRaisesRegex(
                latch.Blocked,
                re.escape("recovery-unauthorized:authorization-mismatch")):
            self.close_case(pin, verified, owner_approval=rogue_owner)
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-evidence-verified")
        self.assertNotIn(latch.CLOSEOUT_PREFIX + OLD_CID + ".json",
                         self.client.versions)

    def test_reserve_owner_must_match_claim_authorization(self):
        pin, _v, _r, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        row, _intake, _pins = self.reservation(closed)
        prepared = self.coord.prepare_extraordinary_reservation(
            pin, reservation=row, now=NOW)
        other = Signer("owner", OTHER_OWNER, "owner-test-2")
        self.pinned["owner"]["owner-test-2"] = other.pinned_entry()
        rogue_owner = other.approve(prepared, dual.PURPOSE_RESERVE_OWNER)
        _owner_row, verifier_row = self.reserve_approvals(prepared)
        with self.assertRaisesRegex(
                latch.Blocked,
                re.escape("recovery-unauthorized:authorization-mismatch")):
            self.coord.grant_extraordinary_reservation(
                pin, reservation=prepared, owner_approval=rogue_owner,
                verifier_approval=verifier_row,
                revalidation_manifest=self._revalidation, now=NOW)
        self.assertEqual(self.coord.state()["state"],
                         "released-after-insufficient-evidence")


class ExtraordinaryCrashTests(ExtraordinaryHarness):
    def test_ack_lost_after_closeout_put_resumes_once(self):
        pin = self.claim_and_fence()
        verified = self.verify_current(pin)
        # Build approvals first: baseline blobs are already pinned, and the
        # lose window below must start at the closeout puts themselves.
        owner_row, verifier_row = self.close_approvals(verified)
        # Upcoming puts: owner blob, verifier blob, C15 closeout.
        self.client.lose_next = ("put_object", self.put_count() + 3)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("recovery-closeout-unverified")):
            self.close_case(pin, verified, owner_approval=owner_row,
                            verifier_approval=verifier_row)
        self.client.lose_next = None
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-evidence-verified")
        released = self.close_case(pin, verified)
        self.assertEqual(released["state"], "released-after-insufficient-evidence")
        versions = self.client.versions[latch.CLOSEOUT_PREFIX + OLD_CID + ".json"]
        self.assertEqual(len(versions), 1)

    def test_ack_lost_after_admission_burns_cid_without_cas(self):
        pin, _closed, _granted, _row, intake, pins = self.full_granted_case()
        # First upcoming put in reserve is the CID16 admission.
        self.client.lose_next = ("put_object", self.put_count() + 1)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, pins))
        self.client.lose_next = None
        self.assertEqual(self.store.inspect()["row"]["generation"], 15)
        self.assertEqual(self.coord.state()["grant"],
                         coordinator.GRANT_EXTRAORDINARY)
        self.assertEqual(self.latch_puts(), [])
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, pins))
        self.assertEqual(self.latch_puts(), [])

    def test_ack_lost_after_cas_confirms_without_second_cas(self):
        pin, _closed, _granted, _row, intake, pins = self.full_granted_case()
        # Upcoming puts: admission, attempt event, latch CAS.
        self.client.lose_next = ("put_object", self.put_count() + 3)
        with self.assertRaisesRegex(
                latch.Blocked, re.escape("successor-reservation-blocked")):
            self.deliver(pin, (intake, pins))
        self.client.lose_next = None
        self.assertEqual(self.store.inspect()["row"]["generation"], 16)
        self.coord.open_case(pin)
        self.assertEqual(self.coord.state()["state"],
                         "extraordinary-reserve-attempted")
        latch_puts = len(self.latch_puts())
        result = self.deliver(pin, (intake, pins))
        self.assertEqual(result["state"], "successor-reserved")
        self.assertEqual(len(self.latch_puts()), latch_puts)
        self.assertEqual(self.coord.state()["state"], "extraordinary-reserved")

    def test_ack_lost_after_fence_event_resumes_idempotently(self):
        pin = self.coord.claim(self.old, exclusion_epoch=1,
                               reason="owner-requested",
                               authorization=self.authorization(1), now=NOW)
        rows = (self._fence_row("control", SESSION_CONTROL_ARN),
                self._fence_row("host", SESSION_HOST_ARN))
        self._fence_rows = rows
        # Upcoming puts: control blob, host blob, challenge blob, fence event.
        self.client.lose_next = ("put_object", self.put_count() + 4)
        with self.assertRaisesRegex(
                (latch.Blocked, recovery.Blocked),
                re.escape("recovery-write-reconciliation-required")):
            self.coord.fence(pin, command={"command_id": OLD_CMD,
                                           "status": "failed"},
                             control=rows[0], host=rows[1], now=NOW)
        self.client.lose_next = None
        result = self.coord.fence(pin, command={"command_id": OLD_CMD,
                                                "status": "failed"},
                                  control=rows[0], host=rows[1], now=NOW)
        self.assertTrue(result.get("idempotent"))
        self.assertEqual(self.coord.state()["state"], "recovery-fenced")


if __name__ == "__main__":
    unittest.main()
