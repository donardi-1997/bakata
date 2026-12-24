"""Offline tests for the Gen15 recovery coordinator (M6/M7/M9 + crash seam).

The ledger suite covers the storage crash matrix. This suite exercises the
coordinator's claim, verification event and closeout boundaries.

No AWS, no real latch, no SSM send: a versioned in-memory S3 fake provides
real IfMatch/IfNoneMatch CAS semantics.
"""
import base64
import copy
import datetime as dt
import hashlib
import io
import json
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
import release_observer_evidence as observer  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_recovery_coordinator as coordinator  # noqa: E402
import release_request_api as requests  # noqa: E402
from test_bakata_ops_preflight import admission_preflight  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
LATER = NOW + dt.timedelta(days=30)
OLD_CID = "1" * 64
OLD_CMD = "660a307b-1111-4111-8111-111111111115"
OLD_NONCE = "a" * 64
OLD_SHA = "a" * 40
NEW_SHA = "5" * 40
NEW_CMD = "7b2c4d5e-2222-4222-8222-222222222216"
OWNER = "11111111-1111-4111-8111-111111111111"
VERIFIER = "22222222-2222-4222-8222-222222222222"
OTHER_VERIFIER = "33333333-3333-4333-8333-333333333333"
ATTESTATION = "a" * 64
OBS_CONTROL = "55555555-5555-4555-8555-555555555555"
OBS_HOST = "66666666-6666-4666-8666-666666666666"
COI_CUSTODIAN = "77777777-7777-4777-8777-777777777777"
COI_IMPLEMENTER = "88888888-8888-4888-8888-888888888888"
COI_REVIEWER = "99999999-9999-4999-8999-999999999999"
SESSION_CONTROL_ARN = "arn:aws:iam::765761474007:role/BakataControlProductionCloseout"
SESSION_HOST_ARN = ("arn:aws:sts::765761474007:assumed-role/"
                    "bakata-control-host-evidence/bco-host-fence")
CLOCK_ANCHOR_DIGEST = hashlib.sha256(b"gen16-clock-anchor").hexdigest()


class _FakeSigner:
    """Deterministic test-only signer (no cryptography library needed).

    The matching verifier below recomputes the same digest from the pinned
    public bytes, so a flipped signature byte is a real negative test.
    This is test scaffolding only; production code never signs.
    """

    def __init__(self, role, signer_id, key_id, seed):
        self.role = role
        self.signer_id = signer_id
        self.key_id = key_id
        self.public_raw = hashlib.sha256(seed.encode()).digest()
        self.fingerprint = hashlib.sha256(self.public_raw).hexdigest()

    def sign(self, message):
        return base64.b64encode(
            hashlib.sha512(self.public_raw + message).digest()).decode()

    def pinned_entry(self):
        # Wide validity: harnesses run at different fixture instants.
        return {
            "public_key_b64": base64.b64encode(self.public_raw).decode(),
            "fingerprint": self.fingerprint, "revoked": False,
            "valid_from": "2020-01-01T00:00:00+00:00",
            "valid_until": "2035-01-01T00:00:00+00:00"}


def _fake_verify(public_key, message, signature):
    return bytes(signature) == hashlib.sha512(
        bytes(public_key) + message).digest()


def signed_authorization(signer, latch_claim, epoch=1, now=NOW, coi=None,
                         clock_anchor_observed_at=None, **changes):
    """Build a v2 claim authorization signed over the exact claim payload."""
    coi = coi or {
        "requester_id": OWNER, "custodian_ids": [COI_CUSTODIAN],
        "implementer_ids": [COI_IMPLEMENTER], "reviewer_ids": [COI_REVIEWER]}
    kwargs = {
        "owner_id": signer.signer_id, "epoch": epoch, "now": now,
        "clock_anchor_source": "cloudtrail-sendcommand",
        "clock_anchor_request_id": "req-clock-anchor-1",
        "clock_anchor_digest": CLOCK_ANCHOR_DIGEST,
        "clock_anchor_observed_at": clock_anchor_observed_at
        or (now - dt.timedelta(hours=1)).isoformat(),
        "coi": coi, "key_id": signer.key_id,
        "fingerprint": signer.fingerprint, "signature_b64": "",
        "signed_at": now}
    kwargs.update(changes)
    unsigned = coordinator.build_authorization(**kwargs)
    digest = coordinator.claim_payload_sha256(unsigned, latch_claim)
    message = dual.signing_message(
        role="owner", purpose=coordinator.CLAIM_PURPOSE, payload_sha256=digest)
    row = dict(unsigned, owner_signature=dict(
        unsigned["owner_signature"], signature_b64=signer.sign(message)))
    return coordinator.validate_authorization(row)


def fence_row(dossier, cid, domain, epoch, signer, session_arn, now=NOW):
    """Put a signed observer envelope, then build its v2 fence row.

    MEDIO-1: ``closed_by``/``policy_fingerprint`` live inside the signed
    payload (and therefore inside the signature), not only on the row.
    """
    policy_fp = hashlib.sha256(requests._canonical({
        "domain": domain, "epoch": epoch,
        "session_arn": session_arn})).hexdigest()
    payload = {"domain": domain, "epoch": epoch,
               "closed": True, "drained": True,
               "closed_by": signer.signer_id,
               "policy_fingerprint": policy_fp}
    unsigned = observer.build_observation(
        session_arn=session_arn, request_id="req-%s-fence-1" % domain,
        captured_at=now, payload=payload, subject=signer.signer_id,
        key_id=signer.key_id, fingerprint=signer.fingerprint,
        signature_b64="")
    message = dual.signing_message(
        role="observer", purpose=observer.PURPOSE,
        payload_sha256=observer.payload_sha256(unsigned))
    signed = observer.build_observation(
        session_arn=session_arn, request_id="req-%s-fence-1" % domain,
        captured_at=now, payload=payload, subject=signer.signer_id,
        key_id=signer.key_id, fingerprint=signer.fingerprint,
        signature_b64=signer.sign(message))
    blob = dossier.put_evidence(cid, requests._canonical(signed))
    return coordinator.build_fence(
        domain=domain, epoch=epoch, closed_by=signer.signer_id,
        session_arn=session_arn, policy_fingerprint=policy_fp,
        evidence_sha256=blob["sha256"], now=now)


class Crash(BaseException):
    pass


class _Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class _Conflict(Exception):
    response = {"Error": {"Code": "PreconditionFailed"}}


class _Denied(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class FakeS3:
    """Versioned object store with exact CAS and injectable faults."""

    def __init__(self):
        self.versions = {}
        self.puts = []
        self.counts = {}
        self.version = 0
        self.crash_at = None      # (operation, n) -> Crash before the call
        self.crash_after = None   # (operation, n) -> Crash after the durable write
        self.lose_next = None     # (operation, n) -> TimeoutError after the write
        self.list_fail = False

    def _tick(self, operation):
        self.counts[operation] = self.counts.get(operation, 0) + 1
        index = self.counts[operation]
        if self.crash_at == (operation, index):
            raise Crash(operation)
        return index

    def seed(self, key, raw):
        self.version += 1
        obj = {"raw": raw, "ETag": '"' + hashlib.md5(raw).hexdigest() + '"',
               "VersionId": "v%d" % self.version, "ContentLength": len(raw),
               "ContentType": "application/json",
               "ServerSideEncryption": "AES256",
               "ChecksumSHA256": requests._checksum(raw)}
        self.versions.setdefault(key, []).append(obj)
        return obj

    def current(self, key):
        rows = self.versions.get(key, [])
        return rows[-1] if rows else None

    def get_object(self, **kw):
        self._tick("get_object")
        key = kw["Key"]
        rows = self.versions.get(key, [])
        if "VersionId" in kw:
            rows = [row for row in rows if row["VersionId"] == kw["VersionId"]]
        obj = rows[-1] if rows else None
        if obj is None or obj.get("DeleteMarker") is True:
            raise _Missing()
        return dict(obj, Body=io.BytesIO(obj["raw"]))

    def put_object(self, **kw):
        index = self._tick("put_object")
        self.puts.append(dict(kw))
        key = kw["Key"]
        old = self.current(key)
        if old is None:
            if kw.get("IfNoneMatch") != "*":
                raise _Conflict()
        elif kw.get("IfMatch") != old["ETag"]:
            raise _Conflict()
        self.version += 1
        raw = kw["Body"]
        obj = {"raw": raw, "ETag": '"' + hashlib.md5(raw).hexdigest() + '"',
               "VersionId": "v%d" % self.version, "ContentLength": len(raw),
               "ContentType": "application/json",
               "ServerSideEncryption": "AES256",
               "ChecksumSHA256": kw.get("ChecksumSHA256")}
        self.versions.setdefault(key, []).append(obj)
        if self.crash_after == ("put_object", index):
            raise Crash("after-put")
        if self.lose_next == ("put_object", index):
            raise TimeoutError("lost response")
        return {k: obj[k] for k in
                ("ETag", "VersionId", "ChecksumSHA256", "ServerSideEncryption")}

    def list_object_versions(self, **kw):
        self._tick("list_object_versions")
        if self.list_fail:
            raise TimeoutError("list")
        prefix = kw["Prefix"]
        versions = []
        markers = []
        for key, rows in self.versions.items():
            if not key.startswith(prefix):
                continue
            for row in rows:
                entry = dict(row, Key=key)
                if row.get("DeleteMarker") is True:
                    markers.append(entry)
                else:
                    versions.append(entry)
        return {"Prefix": prefix, "IsTruncated": False,
                "Versions": versions, "DeleteMarkers": markers,
                "CommonPrefixes": []}


class Harness:
    """Shared fixture: one retained generation 15 with a pre-send admission."""

    def setUp(self):
        self.client = FakeS3()
        self.store = latch.DispatchLatch(self.client)
        self.dossier = recovery.RecoveryDossier(self.client)
        self.owner_signer = _FakeSigner("owner", OWNER, "owner-test-1", "owner-seed")
        self.obs_control_signer = _FakeSigner(
            "observer", OBS_CONTROL, "observer-control-1", "obs-control-seed")
        self.obs_host_signer = _FakeSigner(
            "observer", OBS_HOST, "observer-host-1", "obs-host-seed")
        self.verifier_signer = _FakeSigner(
            "verifier", VERIFIER, "verifier-test-1", "verifier-seed")
        self.pinned_all = {
            "owner": {"owner-test-1": self.owner_signer.pinned_entry()},
            "verifier": {"verifier-test-1": self.verifier_signer.pinned_entry()},
            "observer": {
                "observer-control-1": self.obs_control_signer.pinned_entry(),
                "observer-host-1": self.obs_host_signer.pinned_entry()}}
        self.coord = coordinator.RecoveryCoordinator(
            store=self.store, dossier=self.dossier,
            approval_verifier=_fake_verify, pinned_keys=self.pinned_all)
        self.dispatcher = latch.DispatchLatch(self.client)
        self.now = NOW
        self.old = self.seed_failed_generation()

    def preflight_observation(self, sha=OLD_SHA):
        from test_bakata_ops_preflight import observation
        return observation(sha=sha, observed_at=(NOW - dt.timedelta(hours=1)).isoformat())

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
        observation = self.preflight_observation()
        preflight = {"schema": latch.PREFLIGHT_SCHEMA,
                     "observation": observation,
                     "preflight_sha256": hashlib.sha256(
                         requests._canonical(observation)).hexdigest()}
        history_claim = dict(
            row, phase="reserved", command_id=None,
            updated_at=(NOW - dt.timedelta(minutes=59)).isoformat())
        record = {"schema": latch.HISTORY_SCHEMA_V2, "claim": history_claim,
                  "request_version": "intake-v15", "preflight": preflight}
        self.history_raw = requests._canonical(record)
        self.history = self.client.seed(
            latch.HISTORY_PREFIX + OLD_CID + ".json", self.history_raw)
        return {"row": row, "etag": latch_obj["ETag"],
                "version_id": latch_obj["VersionId"]}

    def evidence(self, claim=None, **changes):
        claim = claim or self.old
        preflight = self.preflight_observation()
        current = preflight["current"]["target"]
        policy = preflight["migration_policy"]["sha256"]
        journal = preflight["journal"]
        row = {
            "schema": recovery.EVIDENCE_SCHEMA,
            "latch": {"generation": claim["row"]["generation"],
                      "phase": claim["row"]["phase"],
                      "correlation_id": claim["row"]["correlation_id"],
                      "command_id": claim["row"]["command_id"],
                      "etag_pinned": True, "generation_current": True,
                      "clock_regressed": False},
            "ssm": {"readable": True, "status": "failed", "response_code": 2,
                    "command_id": claim["row"]["command_id"],
                    "instance_id": ledger.PROD_NODE,
                    "document": ledger.PROD_DOCUMENT, "document_version": "2",
                    "plugin": "installProdRelease", "sha": OLD_SHA},
            "host": {"state": "observed",
                     "baseline_candidates": [hashlib.sha256(
                         self.history_raw).hexdigest()],
                     "baseline_admission_version_id": self.history["VersionId"],
                     "baseline_admission_sha256": hashlib.sha256(
                         self.history_raw).hexdigest(),
                     "baseline_sha": OLD_SHA, "baseline_node": ledger.PROD_NODE,
                     "staging_count": 0, "staging_verified": False,
                     "current_target": current, "baseline_current_target": current,
                     "policy_sha256": policy, "baseline_policy_sha256": policy,
                     "journal_state": journal["state"], "journal_target": journal["target"],
                     "baseline_journal_state": journal["state"],
                     "baseline_journal_target": journal["target"],
                     "receipt_present": False, "closeout_present": False},
            "ledger": "none", "receipt_absence_proven": True,
            "closeout_absence_proven": True, "authorization": "approved"}
        row.update(changes)
        return row

    def reservation(self, sha=OLD_SHA, *, artifact_id=9, run_id=101):
        row = requests.reservation(
            {"sha": sha, "target": "production", "ci_run": 5, "ci_attempt": 1,
             "publisher_run": 7, "publisher_attempt": 1,
             "artifact_id": artifact_id, "github_digest": "sha256:" + "b" * 64},
            OWNER, self.now)
        raw = requests._canonical(row)
        obj = self.client.seed(requests.PREFIX + row["correlation_id"] + ".json",
                               raw)
        return row, {"version_id": obj["VersionId"],
                     "request_sha256": hashlib.sha256(raw).hexdigest()}

    def authorization(self, epoch=1, **changes):
        return signed_authorization(self.owner_signer, self.old, epoch=epoch,
                                    **changes)

    def claim_case(self, epoch=1):
        return self.coord.claim(self.old, exclusion_epoch=epoch,
                                reason="owner-requested",
                                authorization=self.authorization(epoch), now=NOW)

    def fence_rows(self, epoch=1):
        cid = self.old["row"]["correlation_id"]
        return (fence_row(self.dossier, cid, "control", epoch,
                          self.obs_control_signer, SESSION_CONTROL_ARN),
                fence_row(self.dossier, cid, "host", epoch,
                          self.obs_host_signer, SESSION_HOST_ARN))

    def fence_case(self, pin, *, status="failed", epoch=1,
                   now=NOW, reassignment=None):
        rows = self.fence_rows(epoch=epoch)
        return self.coord.fence(
            pin, command={"command_id": OLD_CMD, "status": status},
            control=rows[0], host=rows[1], now=now,
            reassignment=reassignment)

    def reassignment(self, *, previous=1, revoked=True, drained=True):
        return {"schema": coordinator.REASSIGNMENT_SCHEMA,
                "correlation_id": OLD_CID, "previous_epoch": previous,
                "new_epoch": previous + 1, "revoked": revoked,
                "drained": drained, "revocation_sha256": "1" * 64,
                "drain_sha256": "2" * 64, "owner_id": OWNER,
                "owner_attestation": ATTESTATION,
                "created_at": NOW.isoformat(), "execution_authorized": False}

    def entries(self, cid):
        out = []
        for index, source in enumerate(("ssm-invocation", "host-observation",
                                        "receipt-absence", "closeout-absence")):
            blob = self.dossier.put_evidence(
                cid, requests._canonical({"source": source, "index": index}))
            out.append({"key": blob["key"], "version_id": blob["version_id"],
                        "sha256": blob["sha256"], "size": blob["size"],
                        "source": source, "identity": cid,
                        "captured_at": NOW.isoformat(), "challenge": cid,
                        "evaluation": "pass"})
        return out

    def verify_case(self, pin, *, evidence=None, entries=None,
                    verifier=None, expected_ssm=None):
        cid = self.old["row"]["correlation_id"]
        return self.coord.verify(
            pin, evidence=evidence if evidence is not None else self.evidence(),
            expected_ssm=expected_ssm or {
                "document": ledger.PROD_DOCUMENT, "document_version": "2",
                "plugin": "installProdRelease"},
            verifier=verifier or {"id": VERIFIER, "attestation": "e" * 64,
                                  "epoch": 1},
            entries=entries if entries is not None else self.entries(cid),
            now=NOW)

    def approval(self, manifest_sha256, epoch=1):
        return {"schema": coordinator.APPROVAL_SCHEMA,
                "purpose": "release-closeout", "correlation_id": OLD_CID,
                "generation": 15, "latch_etag": self.old["etag"],
                "epoch": epoch, "manifest_sha256": manifest_sha256,
                "owner_id": OWNER, "owner_attestation": ATTESTATION,
                "approved_at": NOW.isoformat(), "execution_authorized": False}

    def revalidation(self, manifest_sha256, entries, epoch=1):
        host_digest = next(entry["sha256"] for entry in entries
                           if entry["source"] == "host-observation")
        return {"schema": coordinator.REVALIDATION_SCHEMA,
                "correlation_id": OLD_CID, "generation": 15,
                "latch_etag": self.old["etag"], "epoch": epoch,
                "manifest_sha256": manifest_sha256,
                "receipt_absence_proven": True,
                "closeout_absence_proven": True,
                "host_identity_sha256": host_digest,
                "host_state_sha256": host_digest,
                "captured_at": NOW.isoformat(), "execution_authorized": False}

    def release_case(self, pin, *, manifest_sha256, entries, evidence=None,
                     decision=None, approval=None, revalidation=None):
        evidence = evidence if evidence is not None else self.evidence()
        decision = decision if decision is not None else recovery.evaluate(evidence)
        return self.coord.release(
            pin,
            approval=approval or self.approval(manifest_sha256),
            revalidation=revalidation or self.revalidation(
                manifest_sha256, entries),
            decision=decision, evidence=evidence,
            interval_start=NOW - dt.timedelta(hours=2), interval_end=NOW,
            failure_reason="install-not-reached", now=NOW)

    def full_case(self):
        claim_pin = self.claim_case()
        self.fence_case(claim_pin)
        verified = self.verify_case(claim_pin)
        released = self.release_case(
            claim_pin, manifest_sha256=verified["manifest_sha256"],
            entries=self.entries(OLD_CID))
        return claim_pin, verified, released


class OneFactOffTests(Harness, unittest.TestCase):
    """M6/§11: every necessary no-effect fact turned off alone must block."""

    def assertBlocked(self, evidence, reason, detail):
        decision = recovery.evaluate(evidence)
        self.assertEqual(decision["decision"], "block")
        self.assertEqual(decision["reason"], reason)
        self.assertEqual(decision["detail"], detail)

    def test_clean_evidence_releases_only_without_authority(self):
        decision = recovery.evaluate(self.evidence())
        self.assertEqual(decision["decision"], "release-verified-no-effect")
        self.assertFalse(decision["execution_authorized"])

    def test_one_fact_off_matrix(self):
        cases = [
            ("ssm-success", lambda r: r["ssm"].update(status="success",
                                                      response_code=0),
             "recovery-conflict", "ssm-success"),
            ("ssm-pending", lambda r: r["ssm"].update(status="pending"),
             "recovery-active", "pending"),
            ("ssm-in-progress", lambda r: r["ssm"].update(status="in-progress"),
             "recovery-active", "in-progress"),
            ("ssm-command", lambda r: r["ssm"].update(
                command_id="99999999-9999-4999-8999-999999999999"),
             "recovery-conflict", "ssm-identity-mismatch"),
            ("ssm-document", lambda r: r["ssm"].update(document="Other-Document"),
             "recovery-conflict", "ssm-identity-mismatch"),
            ("ssm-document-version", lambda r: r["ssm"].update(
                document_version="1"),
             "recovery-conflict", "ssm-identity-mismatch"),
            ("ssm-plugin", lambda r: r["ssm"].update(plugin="other"),
             "recovery-conflict", "ssm-identity-mismatch"),
            ("ssm-unreadable", lambda r: r["ssm"].update(readable=False),
             "recovery-unavailable", "ssm-read-failed"),
            ("host-timeout", lambda r: r["host"].update(state="timeout"),
             "recovery-unavailable", "host-timeout"),
            ("host-unreadable", lambda r: r["host"].update(state="unreadable"),
             "recovery-unavailable", "host-unreadable"),
            ("baseline-missing", lambda r: r["host"].update(
                baseline_candidates=[]), "recovery-uncertain", "baseline-missing"),
            ("baseline-sha", lambda r: r["host"].update(
                baseline_sha="f" * 40), "recovery-uncertain", "baseline-missing"),
            ("baseline-node", lambda r: r["host"].update(
                baseline_node="mi-other"), "recovery-uncertain", "baseline-missing"),
            ("release-partial", lambda r: r["host"].update(staging_count=1),
             "recovery-uncertain", "release-partial"),
            ("release-present", lambda r: r["host"].update(
                staging_count=1, staging_verified=True),
             "recovery-uncertain", "release-present"),
            ("release-ambiguous", lambda r: r["host"].update(staging_count=2),
             "recovery-uncertain", "release-ambiguous"),
            ("current-changed", lambda r: r["host"].update(
                current_target="/srv/bakata/releases/other"),
             "recovery-uncertain", "current-changed"),
            ("policy-changed", lambda r: r["host"].update(
                policy_sha256="9" * 64), "recovery-uncertain", "policy-changed"),
            ("policy-null", lambda r: r["host"].update(
                policy_sha256=None), "recovery-uncertain", "policy-changed"),
            ("journal-switching", lambda r: r["host"].update(
                journal_state="switching"), "recovery-uncertain",
             "journal-transaction"),
            ("journal-verifying", lambda r: r["host"].update(
                journal_state="verifying"), "recovery-uncertain",
             "journal-transaction"),
            ("journal-reconciliation", lambda r: r["host"].update(
                journal_state="reconciliation-required"), "recovery-uncertain",
             "journal-transaction"),
            ("journal-succeeded-this-sha", lambda r: r["host"].update(
                journal_target="/srv/bakata/releases/candidate"),
             "recovery-uncertain", "journal-transaction"),
            ("receipt-present", lambda r: r["host"].update(receipt_present=True),
             "recovery-uncertain", "receipt-present"),
            ("closeout-present", lambda r: r["host"].update(closeout_present=True),
             "recovery-conflict", "closeout-present"),
            ("ledger-success", lambda r: r.update(ledger="success"),
             "recovery-conflict", "ledger-success"),
            ("latch-etag", lambda r: r["latch"].update(etag_pinned=False),
             "recovery-stale", "latch-etag-changed"),
            ("generation", lambda r: r["latch"].update(generation_current=False),
             "recovery-stale", "generation-not-current"),
            ("clock", lambda r: r["latch"].update(clock_regressed=True),
             "recovery-stale", "clock-regressed"),
            ("authorization-missing", lambda r: r.update(authorization="missing"),
             "recovery-unauthorized", "authorization-missing"),
            ("authorization-mismatch", lambda r: r.update(authorization="mismatch"),
             "recovery-unauthorized", "authorization-mismatch"),
        ]
        for name, mutate, reason, detail in cases:
            with self.subTest(name=name):
                row = self.evidence()
                mutate(row)
                self.assertBlocked(row, reason, detail)

    def test_plan_row_5_instance_identity_is_a_conflict_not_invalid(self):
        row = self.evidence()
        row["ssm"]["instance_id"] = "mi-" + "9" * 17
        self.assertBlocked(row, "recovery-conflict", "ssm-identity-mismatch")
        row["ssm"]["instance_id"] = "mi-other"
        self.assertBlocked(row, "recovery-invalid", "evidence-invalid")

    def test_oversized_evidence_is_bounded_and_blocks(self):
        row = self.evidence()
        row["host"]["baseline_candidates"] = ["e" * 64] * 17
        decision = recovery.evaluate(row)
        self.assertEqual(decision["decision"], "block")
        self.assertEqual(decision["reason"], "recovery-invalid")

    def test_baseline_admission_is_required_by_the_coordinator(self):
        pin = self.claim_case()
        self.fence_case(pin)
        row = self.evidence()
        row["host"]["baseline_admission_sha256"] = "f" * 64
        entries = self.entries(OLD_CID)
        puts = len(self.client.puts)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "baseline-missing"):
            self.verify_case(pin, evidence=row, entries=entries)
        self.assertEqual(len(self.client.puts), puts)
        # Matching before/after summaries must use the pinned baseline values.
        row = self.evidence()
        row["host"].update(current_target="/srv/bakata/releases/other",
                           baseline_current_target="/srv/bakata/releases/other")
        self.assertEqual(recovery.evaluate(row)["decision"], "release-verified-no-effect")
        with self.assertRaisesRegex(coordinator.RecoveryBlocked, "baseline-missing"):
            self.verify_case(pin, evidence=row, entries=entries)
        self.assertEqual(len(self.client.puts), puts)

    def test_baseline_candidates_must_be_the_admission_digest(self):
        # D3: the pure decision accepts any single well-formed candidate;
        # the coordinator additionally requires it to be the pinned
        # baseline admission digest itself.
        pin = self.claim_case()
        self.fence_case(pin)
        row = self.evidence()
        row["host"]["baseline_candidates"] = ["e" * 64]
        self.assertEqual(recovery.evaluate(row)["decision"],
                         "release-verified-no-effect")
        entries = self.entries(OLD_CID)
        puts = len(self.client.puts)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "baseline-missing"):
            self.verify_case(pin, evidence=row, entries=entries)
        self.assertEqual(len(self.client.puts), puts)

    def test_release_cannot_replace_the_verified_evidence(self):
        pin = self.claim_case()
        self.fence_case(pin)
        entries = self.entries(OLD_CID)
        verified = self.verify_case(pin, entries=entries)
        row = self.evidence()
        row["host"]["baseline_admission_sha256"] = "f" * 64
        with self.assertRaisesRegex(coordinator.RecoveryBlocked, "evidence-invalid"):
            self.release_case(pin, manifest_sha256=verified["manifest_sha256"],
                              entries=entries, evidence=row)
        self.assertIsNone(self.store.read_closeout(OLD_CID))

    def test_active_command_blocks_recovery_without_ttl(self):
        pin = self.claim_case()
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "recovery-active:pending"):
            self.fence_case(pin, status="pending")
        # Age is never an input: a later clock changes nothing.
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "recovery-active:in-progress"):
            self.fence_case(pin, status="in-progress", now=LATER)


class ConcurrencyTests(Harness, unittest.TestCase):
    """M7: two recoverers, recoverer vs dispatcher, double reserve/record."""

    def test_two_claimers_have_one_winner(self):
        first = self.claim_case(epoch=1)
        second = coordinator.RecoveryCoordinator(store=self.store, approval_verifier=_fake_verify, pinned_keys=self.pinned_all,
                                                 dossier=self.dossier)
        with self.assertRaisesRegex(recovery.Blocked, "recovery-claim-conflict"):
            second.claim(self.old, exclusion_epoch=2, reason="owner-requested",
                         authorization=self.authorization(2), now=NOW)
        claim_key = recovery.claim_key(OLD_CID)
        self.assertEqual(len(self.client.versions[claim_key]), 1)
        self.assertEqual(len(self.client.versions[
            recovery.event_key(OLD_CID, 1)]), 1)
        self.assertEqual(self.coord.state()["state"], "recovery-claimed")
        self.assertEqual(self.coord.state()["grant"], "none")
        self.assertEqual(first["correlation_id"], OLD_CID)

    def test_two_event_writers_have_one_ordinal(self):
        pin = self.claim_case()
        stale = copy.deepcopy(self.coord._case)
        other = coordinator.RecoveryCoordinator(store=self.store, approval_verifier=_fake_verify, pinned_keys=self.pinned_all,
                                                dossier=self.dossier)
        self.fence_case(pin)
        with patch.object(other, "_case_after", return_value=stale):
            with self.assertRaisesRegex(recovery.Blocked,
                                        "recovery-event-conflict"):
                rows = self.fence_rows(epoch=1)
                other.fence(pin, command={"command_id": OLD_CMD, "status": "failed"},
                            control=rows[0], host=rows[1], now=NOW)
        self.assertEqual(len(self.client.versions[
            recovery.event_key(OLD_CID, 2)]), 1)

    def test_recoverer_then_stale_dispatcher(self):
        _pin, _verified, released = self.full_case()
        new_row, new_pins = self.reservation(NEW_SHA, artifact_id=11)
        delivered = self.coord.deliver_successor(
            released["pin"], dispatcher=self.dispatcher,
            correlation_id=new_row["correlation_id"],
            version_id=new_pins["version_id"],
            request_sha256=new_pins["request_sha256"], run_id=202,
            run_attempt=1, now=NOW, alert="none", preflight=admission_preflight(NEW_SHA, NOW))
        self.assertEqual(delivered["generation"], 16)
        # A dispatcher holding the stale Gen15 read loses the CAS.
        stale = self.old
        losing_row, losing_pins = self.reservation("9" * 40, artifact_id=12)
        with patch.object(self.dispatcher, "inspect", return_value=stale):
            with self.assertRaisesRegex(latch.Blocked,
                                        "reconciliation-required"):
                self.dispatcher.reserve(
                    losing_row["correlation_id"],
                    version_id=losing_pins["version_id"],
                    request_sha256=losing_pins["request_sha256"],
                    run_id=203, run_attempt=1, now=NOW,
                    recovery_pin=released["pin"], recovery_dossier=self.dossier,
                    preflight=admission_preflight(losing_row["sha"], NOW))
        self.assertEqual(self.store.inspect()["row"]["generation"], 16)
        self.assertEqual(self.store.inspect()["row"]["phase"], "reserved")

    def test_dispatcher_then_stale_recoverer(self):
        pin = self.claim_case()
        self.fence_case(pin)
        verified = self.verify_case(pin)
        # A dispatcher transition changes the latch ETag before the release.
        self.store.advance(self.store.inspect(), "reconciliation-required",
                           now=NOW)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "recovery-stale"):
            self.release_case(pin, manifest_sha256=verified["manifest_sha256"],
                              entries=self.entries(OLD_CID))
        self.assertIsNone(self.store.read_closeout(OLD_CID))

    def test_double_reserve_same_correlation(self):
        pin, _verified, _released = self.full_case()
        new_row, new_pins = self.reservation(NEW_SHA, artifact_id=11)
        recovery_pins = {"recovery_pin": pin, "recovery_dossier": self.dossier,
                         "preflight": admission_preflight(NEW_SHA, NOW)}
        with patch.object(self.dispatcher, "inspect", return_value=self.old):
            first = self.dispatcher.reserve(
                new_row["correlation_id"], version_id=new_pins["version_id"],
                request_sha256=new_pins["request_sha256"], run_id=202,
                run_attempt=1, now=NOW, **recovery_pins)
            with self.assertRaisesRegex(latch.Blocked, "request-already-seen"):
                self.dispatcher.reserve(
                    new_row["correlation_id"], version_id=new_pins["version_id"],
                    request_sha256=new_pins["request_sha256"], run_id=202,
                    run_attempt=1, now=NOW, **recovery_pins)
        self.assertEqual(len(self.client.versions[
            latch.HISTORY_PREFIX + new_row["correlation_id"] + ".json"]), 1)
        self.assertEqual(self.store.inspect(), first)

    def test_successor_does_not_rebase_on_a_new_cancelled_generation(self):
        pin, _verified, _released = self.full_case()
        new_row, pins = self.reservation(NEW_SHA, artifact_id=11)
        cancelled = dict(self.old["row"], generation=16, phase="cancelled-before-send",
                         command_id=None, correlation_id="8" * 64, nonce="9" * 64, run_id=202)
        reserve = self.dispatcher.reserve

        def race(*args, **kwargs):
            self.client.seed(latch.KEY, requests._canonical(cancelled))
            return reserve(*args, **kwargs)

        puts = len(self.client.puts)
        with patch.object(self.dispatcher, "reserve", side_effect=race):
            with self.assertRaisesRegex(latch.Blocked, "successor-reservation-blocked"):
                self.coord.deliver_successor(
                    pin, dispatcher=self.dispatcher, correlation_id=new_row["correlation_id"],
                    **pins, run_id=203, run_attempt=1, now=NOW, alert="none",
                    preflight=admission_preflight(NEW_SHA, NOW))
        self.assertEqual(self.store.inspect()["row"], cancelled)
        self.assertEqual(len(self.client.puts), puts)

    def test_committed_block_revokes_the_successor_grant(self):
        pin, _verified, _released = self.full_case()
        closed = self.store.read_closeout(OLD_CID)
        self.coord.block(pin, reason="evidence-contradiction", detail=None, evidence=[], now=NOW)
        new_row, pins = self.reservation(NEW_SHA, artifact_id=11)
        puts = len(self.client.puts)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked, "authorization-missing"):
            self.dispatcher.reserve(
                new_row["correlation_id"], **pins, run_id=202, run_attempt=1, now=NOW,
                recovery_pin=pin, recovery_dossier=self.dossier,
                preflight=admission_preflight(NEW_SHA, NOW))
        self.assertEqual(self.coord.state()["grant"], "none")
        self.assertEqual(self.store.read_closeout(OLD_CID), closed)
        self.assertEqual(self.store.inspect(), self.old)
        self.assertEqual(len(self.client.puts), puts)

    def test_successor_requires_readable_approval_evidence(self):
        pin, _verified, _released = self.full_case()
        event = requests._json(self.client.current(recovery.event_key(OLD_CID, 4))["raw"])
        approval_key = recovery.evidence_key(OLD_CID, event["approval_sha256"])
        new_row, pins = self.reservation(NEW_SHA, artifact_id=11)
        get = self.client.get_object

        def deny_approval(**kwargs):
            if kwargs["Key"] == approval_key:
                raise _Denied()
            return get(**kwargs)

        puts = len(self.client.puts)
        with patch.object(self.client, "get_object", side_effect=deny_approval):
            with self.assertRaisesRegex(recovery.Blocked, "recovery-slot-unverified"):
                self.dispatcher.reserve(
                    new_row["correlation_id"], **pins, run_id=202, run_attempt=1, now=NOW,
                    recovery_pin=pin, recovery_dossier=self.dossier,
                    preflight=admission_preflight(NEW_SHA, NOW))
        self.assertEqual(self.store.inspect(), self.old)
        self.assertEqual(len(self.client.puts), puts)

    def test_resume_checks_predecessor_version_even_if_its_bytes_match(self):
        pin, _verified, _released = self.full_case()
        claim_key = recovery.claim_key(OLD_CID)
        same_bytes = self.client.seed(claim_key, self.client.current(claim_key)["raw"])
        wrong_pin = dict(pin, claim_version_id=same_bytes["VersionId"])
        with self.assertRaisesRegex(latch.Blocked, "recovery-chain-unverified"):
            self.coord.open_case(wrong_pin)
        self.assertEqual(self.coord.state()["grant"], "none")

    def test_epoch_reassignment_needs_revocation_and_drain(self):
        pin = self.claim_case()
        with self.assertRaises(ValueError):
            coordinator.validate_reassignment(
                self.reassignment(revoked=False))
        with self.assertRaises(ValueError):
            coordinator.validate_reassignment(
                self.reassignment(drained=False))
        # Fence rows of the old epoch cannot carry a reassignment to epoch+1.
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "record-invalid"):
            self.fence_case(pin, epoch=1,
                            reassignment=self.reassignment(previous=1))
        result = self.fence_case(pin, epoch=2,
                                 reassignment=self.reassignment(previous=1))
        self.assertEqual(result["epoch"], 2)
        self.assertEqual(self.coord.state()["epoch"], 2)
        self.assertEqual(self.coord.state()["state"], "recovery-fenced")

    def test_epoch_bump_without_reassignment_evidence_blocks_on_resume(self):
        # D2: a durable epoch+1 fenced event whose evidence contains no
        # validating reassignment (previous -> new) must not advance the
        # epoch when a fresh coordinator resumes the case.
        pin = self.claim_case()
        claim = self.coord._case["claim"]
        previous = dict(self.coord._case["last"])
        evidence = []
        for row in self.fence_rows(epoch=2):
            blob = self.dossier.put_evidence(OLD_CID, recovery._raw(row))
            evidence.append(blob["sha256"])
        event = recovery.build_coordinator_event(
            claim=claim, previous=previous, state="recovery-fenced",
            reason="exclusion-proven", detail=None,
            evidence=sorted(evidence), now=NOW, epoch=2)
        self.dossier.append_event(
            claim, event,
            claim_version_id=self.coord._case["claim_slot"]["version_id"])
        fresh = coordinator.RecoveryCoordinator(store=self.store,
                                                dossier=self.dossier)
        with self.assertRaisesRegex(latch.Blocked, "recovery-epoch-invalid"):
            fresh.open_case(pin)
        self.assertEqual(fresh.state()["grant"], "none")
        self.assertIsNone(fresh.state()["epoch"])

    def test_claim_revalidates_the_latch_after_the_slot_write(self):
        changed = dict(self.old, etag='"' + "0" * 32 + '"')
        with patch.object(self.store, "inspect",
                          side_effect=[self.old, changed]):
            with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                        "recovery-stale"):
                self.claim_case()
        self.assertEqual(len(self.client.versions[
            recovery.claim_key(OLD_CID)]), 1)
        self.assertNotIn(recovery.event_key(OLD_CID, 1), self.client.versions)

    def test_two_recovery_records_have_one_winner(self):
        pin = self.claim_case()
        self.fence_case(pin)
        stale = copy.deepcopy(self.coord._case)
        other = coordinator.RecoveryCoordinator(store=self.store, approval_verifier=_fake_verify, pinned_keys=self.pinned_all,
                                                dossier=self.dossier)
        self.coord.block(pin, reason="owner-revoked", detail=None,
                         evidence=[], now=NOW)
        with patch.object(other, "_case_after", return_value=stale):
            with self.assertRaisesRegex(recovery.Blocked,
                                        "recovery-event-conflict"):
                other.block(pin, reason="evidence-contradiction", detail=None,
                            evidence=[], now=NOW)
        self.assertEqual(len(self.client.versions[
            recovery.event_key(OLD_CID, 3)]), 1)


class EndToEndTests(Harness, unittest.TestCase):
    """M9: recovery, succession, deploy, verified closeout and one ledger row."""

    def receipt_for(self, cid, command, *, sha, run_id, artifact_id):
        import release_receipt as builder
        import release_receipt_transport as transport
        runtime = "c" * 64
        expected = {"sha": sha, "correlation_id": cid, "target": "production",
                    "ci_run": 5, "ci_attempt": 1, "artifact_id": artifact_id,
                    "github_digest": "sha256:" + "b" * 64,
                    "runtime_digest": runtime, "run_id": run_id,
                    "run_attempt": 1, "command_id": command,
                    "managed_node": ledger.PROD_NODE,
                    "document": ledger.PROD_DOCUMENT, "document_version": "1"}
        receipt = builder.build(
            sha=sha, correlation_id=cid, ci_run=5, ci_attempt=1,
            artifact_id=artifact_id, github_digest=expected["github_digest"],
            runtime_digest=runtime, previous_runtime_digest="d" * 64,
            run_id=run_id, run_attempt=1, command_id=command,
            managed_node=ledger.PROD_NODE, document=ledger.PROD_DOCUMENT,
            document_version="1", observed_at=NOW.isoformat(),
            observed_runtime_digest=runtime, backup_receipt_sha256="e" * 64,
            restore_receipt_sha256="f" * 64,
            checks={key: "pass" for key in ledger.PROD_CHECKS})
        raw = requests._canonical(receipt)
        self.client.seed(transport.PREFIX + cid + ".json", raw)
        stored = self.client.current(transport.PREFIX + cid + ".json")
        return expected, stored["VersionId"], hashlib.sha256(raw).hexdigest()

    def test_recovery_then_succession_deploys_one_ledger_row(self):
        import bakata_ops_closeout as closer
        import release_dispatch as release_dispatch
        old_latch_raw = self.client.current(latch.KEY)["raw"]
        old_latch_version = self.old["version_id"]
        old_history_raw = self.client.current(
            latch.HISTORY_PREFIX + OLD_CID + ".json")["raw"]
        _pin, _verified, _released = self.full_case()
        self.assertEqual(self.coord.state()["grant"],
                         coordinator.GRANT_SUCCESSOR)
        new_row, new_pins = self.reservation(NEW_SHA, artifact_id=11)
        new_preflight = admission_preflight(NEW_SHA, NOW)
        delivered = self.coord.deliver_successor(
            _released["pin"], dispatcher=self.dispatcher,
            correlation_id=new_row["correlation_id"],
            version_id=new_pins["version_id"],
            request_sha256=new_pins["request_sha256"], run_id=202,
            run_attempt=1, now=NOW, alert="none", preflight=new_preflight)
        self.assertEqual(delivered["generation"], 16)
        successor = self.store.inspect()
        self.assertEqual(successor["row"]["phase"], "reserved")
        self.assertNotEqual(successor["row"]["correlation_id"], OLD_CID)
        self.assertNotEqual(successor["row"]["nonce"], OLD_NONCE)
        history = self.client.current(latch.HISTORY_PREFIX + new_row["correlation_id"] + ".json")
        self.assertEqual(requests._json(history["raw"])["preflight"], new_preflight)
        outcome = release_dispatch.dispatch_once(
            self.store, successor, send=lambda _row: NEW_CMD, now=NOW)
        self.assertEqual(outcome["state"], "dispatched")
        self.assertEqual(outcome["command_id"], NEW_CMD)
        self.assertFalse(outcome["deployment_verified"])
        pins = {"sha": NEW_SHA, "target": "production", "ci_run": 5,
                "ci_attempt": 1, "publisher_run": 7, "publisher_attempt": 1,
                "artifact_id": 11, "github_digest": "sha256:" + "b" * 64}
        expected, version, raw_sha = self.receipt_for(
            new_row["correlation_id"], NEW_CMD, sha=NEW_SHA, run_id=202,
            artifact_id=11)
        import bakata_ops_dispatch as dispatch_cli
        receipt = {"schema": dispatch_cli.SCHEMAS[-1], "state": "dispatched",
                   "deployment_verified": False, "sha": NEW_SHA,
                   "correlation_id": new_row["correlation_id"],
                   "command_id": NEW_CMD, "document_version": "1",
                   "created": (NOW - dt.timedelta(minutes=5)).isoformat()}
        closed = closer.execute(
            store=self.store, pins=pins, dispatch_receipt=receipt,
            receipt_version=version, receipt_sha256=raw_sha,
            runtime_digest=expected["runtime_digest"], started_at=None,
            now=NOW)
        self.assertEqual((closed["state"], closed["generation"]),
                         ("closed", 16))
        rows = ledger.parse(self.client.current(
            ledger.STORAGE_KEY)["raw"].decode())
        self.assertEqual([(row["correlation_id"], row["generation"],
                           row["outcome"]) for row in rows],
                         [(new_row["correlation_id"], 16,
                           "succeeded-verified")])
        self.assertNotIn(OLD_CID, [row["correlation_id"] for row in rows])
        # The failed generation is preserved byte-for-byte and never closed
        # as a success; its history is untouched.
        self.assertEqual(self.store.read_closeout(OLD_CID)["outcome"],
                         "failed-verified-no-effect")
        self.assertIn(old_latch_version, [row["VersionId"] for row in
                                          self.client.versions[latch.KEY]])
        self.assertEqual(self.client.versions[latch.KEY][0]["raw"], old_latch_raw)
        self.assertEqual(self.client.current(
            latch.HISTORY_PREFIX + OLD_CID + ".json")["raw"], old_history_raw)
        self.assertEqual(self.store.inspect()["row"]["command_id"], NEW_CMD)
        # Replaying the consumed recovery or its correlation is rejected.
        with self.assertRaisesRegex(latch.Blocked, "request-already-seen"):
            self.dispatcher.reserve(
                new_row["correlation_id"], version_id=new_pins["version_id"],
                request_sha256=new_pins["request_sha256"], run_id=204,
                run_attempt=1, now=NOW)
        self.client.list_object_versions  # the fake exposes no delete API
        self.assertFalse(hasattr(self.client, "delete_object"))


class CrashSeamTests(Harness, unittest.TestCase):
    """Crash/resume at claim, verification and closeout."""

    def test_crash_after_claim_write_resumes_with_one_event(self):
        base = self.client.counts.get("put_object", 0)
        # claim(): authorization evidence put, then the claim put.
        self.client.crash_after = ("put_object", base + 2)
        with self.assertRaises(Crash):
            self.claim_case()
        self.assertEqual(len(self.client.versions[recovery.claim_key(OLD_CID)]), 1)
        self.assertNotIn(recovery.event_key(OLD_CID, 1), self.client.versions)
        self.client.crash_after = None
        pin = self.claim_case()
        self.assertEqual(len(self.client.versions[recovery.claim_key(OLD_CID)]), 1)
        self.assertEqual(len(self.client.versions[
            recovery.event_key(OLD_CID, 1)]), 1)
        self.assertEqual(self.coord.state()["state"], "recovery-claimed")
        self.assertEqual(pin["correlation_id"], OLD_CID)

    def test_lost_event_response_is_completed_once(self):
        pin = self.claim_case()
        self.fence_case(pin)
        verified = self.verify_case(pin)
        with patch.object(self.coord, "_append", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.release_case(pin,
                                  manifest_sha256=verified["manifest_sha256"],
                                  entries=self.entries(OLD_CID))
        # The closeout was committed; the released event is not written yet.
        self.assertIsNotNone(self.store.read_closeout(OLD_CID))
        self.assertNotIn(recovery.event_key(OLD_CID, 4), self.client.versions)
        new_row, pins = self.reservation(NEW_SHA, artifact_id=11)
        puts = len(self.client.puts)
        for recovery_pins in ({}, {"recovery_pin": pin, "recovery_dossier": self.dossier}):
            with self.subTest(recovery_pins=bool(recovery_pins)):
                with self.assertRaises(latch.Blocked):
                    self.dispatcher.reserve(
                        new_row["correlation_id"], **pins, run_id=202, run_attempt=1,
                        now=NOW, preflight=admission_preflight(NEW_SHA, NOW), **recovery_pins)
        self.assertEqual(len(self.client.puts), puts)
        self.assertEqual(self.store.inspect(), self.old)
        # Rerun completes the event exactly once (the closeout is immutable).
        again = self.release_case(pin,
                                  manifest_sha256=verified["manifest_sha256"],
                                  entries=self.entries(OLD_CID))
        self.assertEqual(again["state"], "released-after-verified-no-effect")
        self.assertEqual(len(self.client.versions[
            recovery.event_key(OLD_CID, 4)]), 1)
        rerun = self.release_case(pin,
                                  manifest_sha256=verified["manifest_sha256"],
                                  entries=self.entries(OLD_CID))
        self.assertTrue(rerun.get("idempotent"))
        puts = len(self.client.puts)
        with self.assertRaisesRegex(latch.Blocked, "preflight-required"):
            self.dispatcher.reserve(
                new_row["correlation_id"], **pins, run_id=202, run_attempt=1, now=NOW,
                recovery_pin=pin, recovery_dossier=self.dossier)
        self.assertEqual(len(self.client.puts), puts)

    def test_p3_crash_after_attestation_cas_keeps_one_pinned_event(self):
        pin = self.claim_case()
        self.fence_case(pin)
        entries = self.entries(OLD_CID)
        fenced = self.client.current(recovery.event_key(OLD_CID, 2))
        # verify(): manifest, verifier evidence, then the durable event CAS.
        self.client.crash_after = ("put_object", self.client.counts["put_object"] + 3)
        with self.assertRaises(Crash):
            self.verify_case(pin, entries=entries)
        key = recovery.event_key(OLD_CID, 3)
        committed = self.client.current(key)
        event = requests._json(committed["raw"])
        self.assertEqual(event["previous_version_id"], fenced["VersionId"])
        self.assertEqual(event["state"], "recovery-evidence-verified")
        self.assertEqual(event["grant"], "none")
        self.assertEqual(self.store.inspect(), self.old)
        self.assertIsNone(self.store.read_closeout(OLD_CID))

        self.coord = coordinator.RecoveryCoordinator(store=self.store, dossier=self.dossier, approval_verifier=_fake_verify, pinned_keys=self.pinned_all)
        self.assertTrue(self.coord.state()["closed"])
        puts = len(self.client.puts)
        resumed = self.verify_case(pin, entries=entries)
        self.assertTrue(resumed["idempotent"])
        self.assertEqual(resumed["manifest_sha256"], event["manifest_sha256"])
        self.assertEqual(self.client.versions[key], [committed])
        self.assertEqual(len(self.client.puts), puts)
        self.assertEqual(self.coord.state()["grant"], "none")


class PreflightLatchIntegrationTests(unittest.TestCase):
    """B1: the real compare() output must reach the real DispatchLatch.reserve."""

    SHA = "5" * 40
    PREV_SHA = "6" * 40
    MANIFEST = "a" * 64
    PREV_MANIFEST = "b" * 64
    AUX = "5e626be625991b35e6092e53788282e06eebc9420e23dacdabba13ebbd03c48b"
    INTERNAL = "1" * 64
    EXTERNAL = "2" * 64

    def plan(self):
        return {
            "candidate_sha": self.SHA, "target": "production",
            "ci": {"run_id": 5, "run_attempt": 1, "source_commit": self.SHA},
            "preparation_binding": {
                "schema": "bakata-bco-preparation-binding-v1",
                "source_commit": self.SHA, "target": "production",
                "github_artifact_sha256": self.EXTERNAL,
                "github_artifact_id": 9},
            "selected_artifact_pin": {
                "github_artifact_id": 9,
                "github_artifact_sha256": "sha256:" + self.EXTERNAL},
            "artifact_receipt": {"deployment_authorized": False,
                                 "deployment_performed": False,
                                 "artifact_sha256": self.INTERNAL}}

    def observation(self):
        import bakata_ops_preflight as preflight
        import bakata_ops_targets as targets
        target = targets.PRODUCTION
        return {
            "schema": preflight.SCHEMA, "state": "observed", "transport": "ssm",
            "sha": self.SHA,
            "host": {"managed_node": target.managed_instance,
                     "hostname": target.hostname,
                     "private_ipv4": target.private_ip,
                     "euid": 0, "account": targets.ACCOUNT,
                     "region": targets.REGION},
            "releases_root": "/srv/bakata/releases",
            "selection": {"match_count": 1,
                          "matching_entries": [self.SHA + "-" + self.MANIFEST],
                          "obstructions": []},
            "release": {"name": self.SHA + "-" + self.MANIFEST,
                        "manifest_schema": "bakata-composite-runtime-v1",
                        "manifest_sha256": self.MANIFEST,
                        "source_commit": self.SHA,
                        "bpr_artifact_sha256": self.INTERNAL,
                        "auxiliary_manifest_sha256": self.AUX,
                        "file_count": 934},
            "current": {"is_symlink": True,
                        "target": "/srv/bakata/releases/" + self.PREV_SHA + "-"
                                  + self.PREV_MANIFEST,
                        "manifest_sha256": self.PREV_MANIFEST,
                        "source_commit": self.PREV_SHA,
                        "verified": True, "distinct_from_release": True},
            "journal": {"present": True, "state": "succeeded",
                        "target": "/srv/bakata/releases/" + self.PREV_SHA + "-"
                                  + self.PREV_MANIFEST,
                        "previous": "/srv/bakata/releases/" + "7" * 40 + "-"
                                    + "c" * 64,
                        "sha256": "d" * 64},
            "marker_present": False, "pointer_staging_present": False,
            "journal_staging_present": False, "incoming_present": False,
            "lock": {"present": True, "mode": "0600", "uid": 0,
                     "device": 1, "inode": 2, "shared_lock_acquired": True},
            "migration_policy": {"custody": "pass",
                                 "release_digest": self.MANIFEST,
                                 "policy": "backward-compatible",
                                 "sha256": "e" * 64},
            "backup": {"candidates": 2, "latest": "backup-20261215T000000Z",
                       "latest_manifest_present": True,
                       "latest_captured": (NOW - dt.timedelta(hours=1)).isoformat()},
            "observe_command": {"document_name": "Bakata-Prod-Staging-Observe",
                                "document_version": "1"},
            "observed_at": (NOW - dt.timedelta(minutes=5)).isoformat()}

    def compare(self):
        import bakata_ops_preflight as preflight
        return preflight.compare(
            self.observation(), plan=self.plan(),
            binding=preflight.validate_offline_binding(), auxiliary_manifest_sha256=self.AUX,
            now=NOW)

    def test_real_compare_is_admitted_by_real_reserve(self):
        import bakata_ops_preflight as preflight
        checked = self.compare()
        self.assertEqual(set(checked), {"evidence", "preflight_sha256"})
        preflight.validate_result(checked, plan=self.plan())
        client = FakeS3()
        store = latch.DispatchLatch(client)
        request = requests.reservation(
            {"sha": self.SHA, "target": "production", "ci_run": 5,
             "ci_attempt": 1, "publisher_run": 7, "publisher_attempt": 1,
             "artifact_id": 9, "github_digest": "sha256:" + "b" * 64},
            OWNER, NOW)
        raw = requests._canonical(request)
        intake = client.seed(requests.PREFIX + request["correlation_id"] + ".json",
                             raw)
        claim = store.reserve(
            request["correlation_id"], version_id=intake["VersionId"],
            request_sha256=hashlib.sha256(raw).hexdigest(), run_id=101,
            run_attempt=1, now=NOW, preflight=checked)
        self.assertEqual(claim["row"]["phase"], "reserved")
        stored = client.current(
            latch.HISTORY_PREFIX + request["correlation_id"] + ".json")
        record = requests._json(stored["raw"])
        self.assertEqual(record["schema"], latch.HISTORY_SCHEMA_V2)
        self.assertEqual(record["preflight"]["evidence"]["sha"], self.SHA)

    def test_tampered_compare_output_never_writes(self):
        import bakata_ops_preflight as preflight
        checked = self.compare()
        client = FakeS3()
        store = latch.DispatchLatch(client)
        request = requests.reservation(
            {"sha": self.SHA, "target": "production", "ci_run": 5,
             "ci_attempt": 1, "publisher_run": 7, "publisher_attempt": 1,
             "artifact_id": 9, "github_digest": "sha256:" + "b" * 64},
            OWNER, NOW)
        raw = requests._canonical(request)
        intake = client.seed(requests.PREFIX + request["correlation_id"] + ".json",
                             raw)
        tampered = dict(checked, preflight_sha256="f" * 64)
        with self.assertRaisesRegex(latch.Blocked, "preflight-invalid"):
            store.reserve(
                request["correlation_id"], version_id=intake["VersionId"],
                request_sha256=hashlib.sha256(raw).hexdigest(), run_id=101,
                run_attempt=1, now=NOW, preflight=tampered)
        self.assertEqual(client.puts, [])
        self.assertIsNone(store.inspect())


class CliAdapterTests(Harness, unittest.TestCase):
    """The operator adapter shares the same closed library transitions."""

    def args(self, **values):
        import argparse
        base = {"command": None, "now": None, "output": None}
        base.update(values)
        return argparse.Namespace(**base)

    def test_claim_and_status_with_injected_session(self):
        import bakata_ops_recovery as cli
        auth = self.authorization(1)
        sig = auth["owner_signature"]
        summary = cli.run(
            self.args(command="claim", epoch=1, reason="owner-requested",
                      owner_id=OWNER, owner_key_id=sig["key_id"],
                      owner_fingerprint=sig["fingerprint"],
                      owner_signature_b64=sig["signature_b64"],
                      owner_signed_at=sig["signed_at"],
                      clock_anchor_source=auth["clock_anchor_source"],
                      clock_anchor_request_id=auth["clock_anchor_request_id"],
                      clock_anchor_digest=auth["clock_anchor_digest"],
                      clock_anchor_observed_at=auth["clock_anchor_observed_at"],
                      coi=auth["coi"]),
            closeout_client=self.client, now=NOW,
            pinned_keys=self.pinned_all, approval_verifier=_fake_verify)
        self.assertEqual(summary["state"], "recovery-claimed")
        status = cli.run(self.args(command="status", correlation_id=OLD_CID),
                         closeout_client=self.client, now=NOW)
        self.assertEqual(status["state"], "recovery-claimed")
        self.assertEqual(status["grant"], coordinator.GRANT_NONE)
        self.assertTrue(status["closed"])

    def test_successor_requires_the_dispatcher_session(self):
        import bakata_ops_recovery as cli
        with self.assertRaisesRegex(cli.Blocked, "dispatcher-session-required"):
            cli.run(self.args(command="successor", case="x", reservation="x",
                              run_id=1, run_attempt=1),
                    closeout_client=self.client, now=NOW)

    def test_standalone_cli_requires_authenticated_adapter(self):
        from contextlib import redirect_stdout
        import bakata_ops_recovery as cli
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(["status", "--correlation-id", OLD_CID]), 2)
        self.assertEqual(json.loads(output.getvalue())["reason"],
                         "authenticated-recovery-adapter-required")


if __name__ == "__main__":
    unittest.main()
