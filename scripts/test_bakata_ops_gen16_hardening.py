"""Gen16 operational hardening negatives (F1-F18), offline only.

No AWS, no SSM send, no real latch: an in-memory FakeS3 provides CAS
semantics. Synthetic signers are test-only; production code never signs.
Findings map to docs/bakata-gen16-extraordinary-succession.md section 6.
"""
import argparse
import base64
import copy
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))

import release_dispatch_latch as latch  # noqa: E402
import release_dual_approval as dual  # noqa: E402
import release_observer_evidence as observer  # noqa: E402
import release_recovery as recovery  # noqa: E402
import release_recovery_coordinator as coordinator  # noqa: E402
import release_recovery_iam as iam  # noqa: E402
import release_request_api as requests  # noqa: E402
from test_bakata_ops_extraordinary_succession import (  # noqa: E402
    NEW_SHA, ExtraordinaryHarness)
from test_bakata_ops_preflight import admission_preflight  # noqa: E402
from test_bakata_ops_recovery_coordinator import (  # noqa: E402
    COI_CUSTODIAN, NOW, OBS_CONTROL, OLD_CID, OWNER, SESSION_CONTROL_ARN,
    VERIFIER, Harness, _FakeSigner, _fake_verify)

EXAMPLE = ROOT / "infra/ops-control/examples/baseline-decision-v2-synthetic.json"
DOC = ROOT / "docs/bakata-gen16-extraordinary-succession.md"
CID = "a" * 64


def _example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _recompute_inventory(row):
    row["source_entries"] = sorted(row["source_entries"],
                                   key=lambda item: item["source"])
    row["source_inventory_sha256"] = recovery.baseline_source_inventory_sha256(
        row["source_entries"])
    return row


class BaselineV2Tests(unittest.TestCase):
    def test_synthetic_example_is_valid_shape_and_pinned_in_doc(self):
        row = _example()
        recovery.validate_baseline_decision_v2(row)
        self.assertEqual(row["schema"],
                         "bakata-control-dispatch-recovery-baseline-decision-v2")
        self.assertIs(row["execution_authorized"], False)
        self.assertEqual({entry["source"] for entry in row["source_entries"]},
                         set(recovery.BASELINE_SOURCES))
        self.assertTrue(all(entry["outcome"] in recovery.BASELINE_OUTCOMES
                            for entry in row["source_entries"]))
        digest = hashlib.sha256(EXAMPLE.read_bytes()).hexdigest()
        self.assertIn(digest, DOC.read_text(encoding="utf-8"))

    def test_posterior_capture_needs_explicit_label(self):
        row = _example()
        row["source_entries"][0]["captured_at"] = "2026-12-16T10:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(_recompute_inventory(row))
        row = _example()
        row["source_entries"][0]["captured_at"] = "2026-12-16T10:00:00+00:00"
        row["source_entries"][0]["coverage"] = "posterior-non-baseline"
        # Still non-PASS, still inventory only -- but the shape is honest.
        recovery.validate_baseline_decision_v2(_recompute_inventory(row))

    def test_created_at_never_substitutes_captured_at(self):
        row = _example()
        del row["source_entries"][0]["captured_at"]
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(row)
        row = _example()
        row["source_entries"] = row["source_entries"][:-1]
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(_recompute_inventory(row))

    def test_pass_outcome_and_tampered_inventory_block(self):
        row = _example()
        row["source_entries"][0]["outcome"] = "pass"
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(_recompute_inventory(row))
        row = _example()
        row["source_inventory_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(row)
        row = _example()
        row["execution_authorized"] = True
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(row)
        row = _example()
        row["owner_decision"]["subject"] = row["verifier"]["subject"]
        with self.assertRaisesRegex(ValueError, "baseline-decision-invalid"):
            recovery.validate_baseline_decision_v2(row)


class ObserverContractTests(unittest.TestCase):
    def _signed(self, signer):
        payload = {"domain": "control", "epoch": 1, "closed": True}
        unsigned = observer.build_observation(
            session_arn=SESSION_CONTROL_ARN, request_id="req-observer-1",
            captured_at=NOW, payload=payload, subject=signer.signer_id,
            key_id=signer.key_id, fingerprint=signer.fingerprint,
            signature_b64="")
        message = dual.signing_message(
            role="observer", purpose=observer.PURPOSE,
            payload_sha256=observer.payload_sha256(unsigned))
        return observer.build_observation(
            session_arn=SESSION_CONTROL_ARN, request_id="req-observer-1",
            captured_at=NOW, payload=payload, subject=signer.signer_id,
            key_id=signer.key_id, fingerprint=signer.fingerprint,
            signature_b64=signer.sign(message))

    def setUp(self):
        self.signer = _FakeSigner("observer", OBS_CONTROL, "obs-1", "seed-obs")
        self.pinned = {"observer": {"obs-1": self.signer.pinned_entry()}}

    def test_valid_signed_observation_verifies(self):
        row = self._signed(self.signer)
        observer.verify_observation(row, pinned_keys=self.pinned,
                                    verifier=_fake_verify, now=NOW)

    def test_fabricated_evidence_without_valid_signature_blocks(self):
        row = self._signed(self.signer)
        forged = bytearray(base64.b64decode(row["signature_b64"]))
        forged[0] ^= 1
        row = dict(row, signature_b64=base64.b64encode(bytes(forged)).decode())
        with self.assertRaises(observer.ObservationBlocked):
            observer.verify_observation(row, pinned_keys=self.pinned,
                                        verifier=_fake_verify, now=NOW)
        # No pinned observer key at all also fails closed.
        with self.assertRaises(observer.ObservationBlocked):
            observer.verify_observation(self._signed(self.signer),
                                        pinned_keys=None,
                                        verifier=_fake_verify, now=NOW)

    def test_raw_digest_and_session_arn_are_binding(self):
        row = self._signed(self.signer)
        tampered = dict(row, payload={"domain": "control", "epoch": 2})
        with self.assertRaisesRegex(observer.ObservationBlocked, "raw-mismatch"):
            observer.validate_observation(tampered)
        bad_arn = dict(row, session_arn="arn:aws:iam::999999999999:role/x")
        with self.assertRaises(observer.ObservationBlocked):
            observer.validate_observation(bad_arn)


class FenceV2Tests(unittest.TestCase):
    def test_boolean_only_fence_row_is_rejected(self):
        legacy = {"schema": coordinator.FENCE_SCHEMA, "domain": "control",
                  "epoch": 1, "closed": True, "drained": True,
                  "evidence_sha256": "c" * 64, "captured_at": NOW.isoformat(),
                  "execution_authorized": False}
        with self.assertRaisesRegex(ValueError, "invalid-fence"):
            coordinator.validate_fence(legacy)
        # ...while the legacy validator still reads it (readability only).
        coordinator.validate_fence_v1(legacy)

    def test_v2_fence_requires_every_pinned_field(self):
        row = coordinator.build_fence(
            domain="control", epoch=1, closed_by=OBS_CONTROL,
            session_arn=SESSION_CONTROL_ARN, policy_fingerprint="a" * 64,
            evidence_sha256="b" * 64, now=NOW)
        coordinator.validate_fence(row)
        for dropped in ("closed_by", "session_arn", "policy_fingerprint",
                        "evidence_sha256"):
            broken = {key: value for key, value in row.items() if key != dropped}
            with self.assertRaisesRegex(ValueError, "invalid-fence"):
                coordinator.validate_fence(broken)
        zero = dict(row, policy_fingerprint="0" * 64)
        with self.assertRaisesRegex(ValueError, "invalid-fence"):
            coordinator.validate_fence(zero)


class ClaimHardeningTests(Harness, unittest.TestCase):
    def test_forged_claim_signature_blocks_before_any_write(self):
        auth = self.authorization(1)
        sig = bytearray(base64.b64decode(auth["owner_signature"]["signature_b64"]))
        sig[0] ^= 1
        auth = dict(auth, owner_signature=dict(
            auth["owner_signature"],
            signature_b64=base64.b64encode(bytes(sig)).decode()))
        before = len(self.client.puts)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "authorization-mismatch"):
            self.coord.claim(self.old, exclusion_epoch=1,
                             reason="owner-requested", authorization=auth,
                             now=NOW)
        self.assertEqual(len(self.client.puts), before)

    def test_bare_owner_attestation_never_reaches_storage(self):
        legacy = {"schema": coordinator.AUTHORIZATION_SCHEMA,
                  "purpose": "recovery-claim", "owner_id": OWNER,
                  "owner_attestation": "a" * 64, "epoch": 1,
                  "created_at": NOW.isoformat(), "execution_authorized": False}
        before = len(self.client.puts)
        with self.assertRaisesRegex(ValueError, "invalid-authorization"):
            self.coord.claim(self.old, exclusion_epoch=1,
                             reason="owner-requested", authorization=legacy,
                             now=NOW)
        self.assertEqual(len(self.client.puts), before)

    def test_future_clock_anchor_blocks_before_any_write(self):
        import datetime as dt
        auth = self.authorization(
            1, clock_anchor_observed_at=(NOW + dt.timedelta(hours=1)).isoformat())
        before = len(self.client.puts)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "clock-regressed"):
            self.coord.claim(self.old, exclusion_epoch=1,
                             reason="owner-requested", authorization=auth,
                             now=NOW)
        self.assertEqual(len(self.client.puts), before)

    def test_coi_verifier_is_rejected(self):
        pin = self.claim_case()
        self.fence_case(pin)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "authorization-mismatch"):
            self.verify_case(
                pin, verifier={"id": COI_CUSTODIAN, "attestation": "e" * 64,
                               "epoch": 1})

    def test_fabricated_fence_evidence_digest_blocks(self):
        pin = self.claim_case()
        rows = self.fence_rows(epoch=1)
        forged = dict(rows[0], evidence_sha256="e" * 64)
        with self.assertRaisesRegex(coordinator.RecoveryBlocked,
                                    "evidence-invalid"):
            self.coord.fence(
                pin, command={"command_id": self.old["row"]["command_id"],
                              "status": "failed"},
                control=forged, host=rows[1], now=NOW)
        self.assertEqual(self.coord.state()["state"], "recovery-claimed")

    def test_second_claim_cannot_supersede_the_first(self):
        # F6 accepted DoS: the create-only claim slot is immutable in this
        # increment; a higher-epoch second claim blocks and the first pin
        # still opens the case. See the runbook risk acceptance.
        pin = self.claim_case()
        other = coordinator.RecoveryCoordinator(
            store=self.store, dossier=self.dossier,
            approval_verifier=_fake_verify, pinned_keys=self.pinned_all)
        with self.assertRaisesRegex(recovery.Blocked, "recovery-claim-conflict"):
            other.claim(self.old, exclusion_epoch=2, reason="owner-requested",
                        authorization=self.authorization(2), now=NOW)
        self.assertEqual(self.coord.open_case(pin)["state"], "recovery-claimed")
        self.assertEqual(
            len(self.client.versions[recovery.claim_key(OLD_CID)]), 1)

    def test_latch_current_and_versioned_reads_must_agree(self):
        current = self.store.inspect()
        pinned = self.store.inspect_version(current["version_id"])
        self.assertEqual(current, pinned)
        self.assertEqual(
            self.store.current_matches_version(current["version_id"]), current)
        with self.assertRaises(latch.Blocked):
            self.store.inspect_version("no-such-version")
        with self.assertRaises(latch.Blocked):
            self.store.current_matches_version("no-such-version")


class AbsenceConditionTests(unittest.TestCase):
    def _adapter(self):
        return iam.session_policy("adapter", "adapter", correlation_id=CID)

    def _absence_row(self, policy):
        return next(row for row in policy["Statement"]
                    if row["Sid"] == "ProveCaseCloseoutAbsence")

    def test_exact_absence_conditions_are_rendered(self):
        row = self._absence_row(self._adapter())
        self.assertEqual(row["Condition"]["NumericEquals"],
                         {"s3:max-keys": "1"})
        self.assertEqual(row["Condition"]["Null"], {
            "s3:delimiter": "true", "s3:key-marker": "true",
            "s3:version-id-marker": "true", "s3:start-after": "true"})

    def test_loose_or_wrong_absence_conditions_block(self):
        mutations = []
        zero = copy.deepcopy(self._adapter())
        self._absence_row(zero)["Condition"]["NumericEquals"]["s3:max-keys"] = "0"
        mutations.append(zero)
        two = copy.deepcopy(self._adapter())
        self._absence_row(two)["Condition"]["NumericEquals"]["s3:max-keys"] = "2"
        mutations.append(two)
        missing_null = copy.deepcopy(self._adapter())
        del self._absence_row(missing_null)["Condition"]["Null"]
        mutations.append(missing_null)
        delimiter = copy.deepcopy(self._adapter())
        self._absence_row(delimiter)["Condition"]["StringEquals"][
            "s3:delimiter"] = ""
        mutations.append(delimiter)
        marker = copy.deepcopy(self._adapter())
        self._absence_row(marker)["Condition"]["Null"]["s3:key-marker"] = "false"
        mutations.append(marker)
        less_than = copy.deepcopy(self._adapter())
        cond = self._absence_row(less_than)["Condition"]
        cond["NumericLessThanEquals"] = cond.pop("NumericEquals")
        mutations.append(less_than)
        for changed in mutations:
            with self.assertRaises(iam.InvalidPolicy):
                iam.validate(changed, name="adapter", contract="adapter",
                             correlation_id=CID)

    def test_latch_version_read_requires_version_id_presence(self):
        for name, contract, params in (
                ("adapter", "adapter", {"correlation_id": CID}),
                ("verifier", "verifier", {"correlation_id": CID})):
            policy = iam.session_policy(name, contract, **params)
            row = next(item for item in policy["Statement"]
                       if item["Sid"] == "ReadPinnedPredecessorLatchVersion")
            self.assertEqual(
                row["Condition"]["Null"], {"s3:VersionId": "false"})
            broken = copy.deepcopy(policy)
            target = next(item for item in broken["Statement"]
                          if item["Sid"] == "ReadPinnedPredecessorLatchVersion")
            del target["Condition"]["Null"]
            with self.assertRaises(iam.InvalidPolicy):
                iam.validate(broken, name=name, contract=contract, **params)


class VerifierSeparationTests(unittest.TestCase):
    def test_verifier_identity_policy_is_read_only_without_session(self):
        doc = iam.proposal("verifier")
        self.assertNotEqual(doc["role_arn"],
                            iam.proposal("adapter")["role_arn"])
        allowed = set()
        for row in doc["identity_policy_additions"]["Statement"]:
            action = row["Action"]
            allowed.update([action] if isinstance(action, str) else action)
        self.assertLessEqual(allowed, {"s3:GetObject", "s3:GetObjectVersion",
                                       "s3:ListBucketVersions"})
        boundary = doc["separation"]["permissions_boundary"]["Statement"]
        self.assertEqual(len(boundary), 1)
        self.assertEqual(boundary[0]["Effect"], "Deny")
        self.assertIn("s3:PutObject", boundary[0]["Action"])
        self.assertIn("ssm:SendCommand", boundary[0]["Action"])
        self.assertIs(doc["separation"]["session_policy_is_load_bearing"], False)

    def test_trust_requires_mfa_and_github_gap_is_documented(self):
        for name in ("adapter", "verifier", "succession"):
            doc = iam.proposal(name)
            for contract in doc["session_contracts"].values():
                self.assertEqual(
                    contract["trust_condition"]["Bool"]
                    ["aws:MultiFactorAuthPresent"], "true")
        gap = iam.proposal("verifier")["github_protection_precondition"]
        self.assertIn("prevent self-review", gap["required_before_use"])
        self.assertIn("not changed by this file", gap["required_before_use"])


class CliHardeningTests(unittest.TestCase):
    def _main(self, argv):
        import bakata_ops_recovery as cli
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(argv)
        return code, json.loads(output.getvalue())

    def test_new_subcommands_fail_closed_without_adapter(self):
        cases = [
            ["verify-current-state", "--case", "x", "--baseline-decision", "x",
             "--current-evidence", "x", "--entries", "x",
             "--verifier-id", "11111111-1111-4111-8111-111111111111"],
            ["prepare-extraordinary-reservation", "--case", "x",
             "--reservation", "x"],
            ["require-extraordinary-successor", "--case", "x",
             "--predecessor", "x", "--closeout", "x", "--reservation-pin", "x",
             "--successor-correlation-id", "a" * 64, "--run-id", "1",
             "--run-attempt", "1", "--intake-version-id", "v1",
             "--intake-request-sha256", "b" * 64, "--preflight", "x"],
            ["close-insufficient-evidence", "--case", "x",
             "--owner-approval", "x", "--verifier-approval", "x",
             "--failure-reason", "baseline-irreconstructible"],
        ]
        for argv in cases:
            with self.subTest(command=argv[0]):
                code, payload = self._main(argv)
                self.assertEqual(code, 2)
                self.assertEqual(payload["reason"],
                                 "authenticated-recovery-adapter-required")

    def test_cli_claim_without_signature_is_rejected(self):
        import bakata_ops_recovery as cli
        args = argparse.Namespace(
            command="claim", now=None, output=None, epoch=1,
            reason="owner-requested", owner_id=OWNER)
        with self.assertRaisesRegex(cli.Blocked, "owner-signature-required"):
            cli.run(args, closeout_client=object(), now=NOW)


class ExtraordinaryCliTests(ExtraordinaryHarness):
    def _write(self, directory, name, row):
        path = Path(directory) / name
        path.write_text(json.dumps(row), encoding="utf-8")
        return str(path)

    def _args(self, **values):
        base = {"command": None, "now": None, "output": None}
        base.update(values)
        return argparse.Namespace(**base)

    def test_cli_verify_current_then_close_insufficient(self):
        import bakata_ops_recovery as cli
        pin = self.claim_and_fence()
        with tempfile.TemporaryDirectory() as tmp:
            verified = cli.run(
                self._args(
                    command="verify-current-state",
                    case=self._write(tmp, "case.json", pin),
                    baseline_decision=self._write(
                        tmp, "baseline.json", self.baseline_decision()),
                    current_evidence=self._write(
                        tmp, "evidence.json", self.current_evidence()),
                    entries=self._write(tmp, "entries.json", self.cut_entries()),
                    verifier_id=VERIFIER),
                closeout_client=self.client, pinned_keys=self.pinned, now=NOW)
            self.assertEqual(verified["state"],
                             "extraordinary-evidence-verified")
            owner_row, verifier_row = self.close_approvals(verified)
            released = cli.run(
                self._args(
                    command="close-insufficient-evidence",
                    case=self._write(tmp, "case.json", pin),
                    owner_approval=self._write(tmp, "owner.json", owner_row),
                    verifier_approval=self._write(
                        tmp, "verifier.json", verifier_row),
                    failure_reason="baseline-irreconstructible"),
                closeout_client=self.client, pinned_keys=self.pinned, now=NOW)
            self.assertEqual(released["state"],
                             "released-after-insufficient-evidence")

    def test_cli_prepare_and_require_extraordinary(self):
        import bakata_ops_recovery as cli
        pin, _closed, _granted, _row, _intake, _pins = self.full_granted_case()
        # full_granted_case already minted+granted; require is read-only.
        row = _row
        intake = _intake
        pins = _pins
        closed = self.store.read_closeout(OLD_CID)
        granted_pin = _granted["reservation_pin"]
        with tempfile.TemporaryDirectory() as tmp:
            result = cli.run(
                self._args(
                    command="require-extraordinary-successor",
                    case=self._write(tmp, "case.json", pin),
                    predecessor=self._write(tmp, "pred.json", self.old),
                    closeout=self._write(tmp, "closeout.json", closed),
                    reservation_pin=self._write(
                        tmp, "rpin.json", granted_pin),
                    successor_correlation_id=intake["correlation_id"],
                    run_id=row["successor_run_id"], run_attempt=1,
                    intake_version_id=pins["version_id"],
                    intake_request_sha256=pins["request_sha256"],
                    preflight=self._write(
                        tmp, "preflight.json", admission_preflight(NEW_SHA, NOW))),
                closeout_client=self.client, pinned_keys=self.pinned, now=NOW)
            self.assertEqual(result["state"],
                             "extraordinary-successor-required")
            self.assertEqual(result["successor_correlation_id"],
                             intake["correlation_id"])

    def test_cli_prepare_mints_nonce(self):
        import bakata_ops_recovery as cli
        pin, _v, _r, closed = self.full_closed_case()
        self._revalidation = self.revalidation_manifest()
        template, _intake, _pins = self.reservation(closed)
        with tempfile.TemporaryDirectory() as tmp:
            prepared = cli.run(
                self._args(
                    command="prepare-extraordinary-reservation",
                    case=self._write(tmp, "case.json", pin),
                    reservation=self._write(tmp, "template.json", template)),
                closeout_client=self.client, pinned_keys=self.pinned, now=NOW)
        self.assertEqual(prepared["state"],
                         "extraordinary-reservation-prepared")
        self.assertNotEqual(prepared["successor_nonce"],
                            template["successor_nonce"])


class PowerShellEvidenceScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "scripts/gen16-owner-evidence.ps1").read_text(
            encoding="utf-8")

    def test_read_only_shape_and_guards(self):
        text = self.text
        self.assertIn("--no-paginate", text)
        self.assertIn("$LASTEXITCODE", text)
        self.assertIn("SHA256SUMS.txt", text)
        self.assertIn("manifest.json", text)
        self.assertIn("restricted", text)
        self.assertIn("shared", text)
        self.assertIn("lookup-events", text)
        self.assertIn("list-object-versions", text)
        self.assertIn("'default'", text)
        self.assertIn("Get-FileHash", text)
        self.assertIn("'--max-keys', '1'", text.replace('"', "'"))

    def test_no_mutating_invocation_is_present(self):
        forbidden = [
            r"ssm\s+send-command", r"ssm\s+start-session",
            r"s3api\s+put-object", r"put-object", r"delete-object",
            r"--force", r"--overwrite", r"--delete", r"--replace",
            r"s3\s+(cp|sync|mv|rm)\b", r"aws\s+s3\s+cp",
        ]
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(
                    re.search(pattern, self.text, flags=re.IGNORECASE))


class DesignAnnexTests(unittest.TestCase):
    def test_annex_pins_design_digests_and_declares_gap(self):
        text = DOC.read_text(encoding="utf-8")
        for name in ("sol-extraordinary-succession-design.md",
                     "sol-latch-recovery-design.md", "subq-test-plan.md"):
            self.assertIn(name, text)
        for digest in (
                "7274033f3c587ae4a8ea5d2653b3e2dda2b9667f52107fa7659d5d6c711",
                "d148d8b2b3511bd55243c274afa3de117a70b2b226a735f4494d3e53a63140a7",
                "e4933a00dd4eb2f2505e27712a7b4f6996e8b7e75e7b326ca7c465bf5b56b342"):
            self.assertIn(digest, text)
        self.assertIn("no están versionados en este repositorio", text)


if __name__ == "__main__":
    unittest.main()
