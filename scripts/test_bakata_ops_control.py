#!/usr/bin/env python3
"""Offline tests for the read-only Control CLI (commits, status, rollback-plan).

Fixtures are borrowed from the closeout-pull suite. Fake clients record every
call so the tests prove the CLI never signs and never writes S3.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import bakata_ops_control as control  # noqa: E402
import release_center as center  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_dual_approval as dual  # noqa: E402
import release_pull_closeout as pull  # noqa: E402
import release_receipt_transport as transport  # noqa: E402
import test_bakata_ops_closeout_pull as fixtures  # noqa: E402

fx = fixtures.fx
READ_ONLY = {"get_object", "head_object", "list_object_versions",
             "list_objects_v2"}
SHA_A = "a" * 40
SHA_B = "b" * 40
SUCCESSOR = {"correlation_id": "d" * 64, "request_sha256": "e" * 64}


def run(argv, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = control.main(argv, **kwargs)
    return code, out.getvalue(), err.getvalue()


class Recording:
    """Delegating client that records the name of every call."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)
        return call


def commit_item(sha, message):
    return {"sha": sha, "commit": {"message": message, "author": {
        "name": "dev", "date": "2026-12-17T10:00:00Z"}}, "author": None}


class CommitsTests(unittest.TestCase):
    def github(self, path):
        self.paths.append(path)
        if path.startswith("commits?"):
            return [commit_item(SHA_A, "feat: a\n\nbody"),
                    commit_item(SHA_B, "fix: b")]
        raise AssertionError("unexpected github path " + path)

    def setUp(self):
        self.paths = []

    def patches(self):
        def full_ci(github, sha):
            return ({"state": "success", "verified": True, "run_id": 1,
                     "attempt": 1} if sha == SHA_A else
                    {"state": "failed", "verified": False, "run_id": 2,
                     "attempt": 1})

        def artifact(github, sha):
            return {"state": "listed", "artifact_id": 7} if sha == SHA_A else {
                "state": "missing", "artifact_id": None}
        return (mock.patch.object(center, "full_ci", full_ci),
                mock.patch.object(center, "store_artifact", artifact),
                mock.patch.object(center, "deployed", lambda github, target: {
                    "target": target, "deployment_id": 3, "sha": SHA_B,
                    "state": "success", "created_at": None}))

    def test_table_is_select_ready(self):
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            code, out, err = run(["commits", "--per-page", "2"],
                                 github=self.github)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), [
            "SHA", "CI", "ARTIFACT", "DEPLOYED", "ELIGIBLE"])
        first = lines[1].split(None, 4)
        self.assertEqual(first[:4], [SHA_A, "success", "listed", "no"])
        self.assertTrue(first[4].startswith("yes") or
                        "operator-approval-required" in first[4])
        second = lines[2].split(None, 4)
        self.assertEqual(second[:4], [SHA_B, "failed", "missing", "yes"])
        self.assertIn("already-deployed", second[4])
        self.assertIn("full-ci-failed", second[4])

    def test_json_output_uses_center_eligibility(self):
        p1, p2, p3 = self.patches()
        with p1, p2, p3:
            code, out, _ = run(["commits", "--per-page", "2", "--json"],
                               github=self.github)
        rows = json.loads(out)["commits"]
        expected = center.eligibility(
            SHA_A, "production", on_main=True,
            ci={"state": "success", "verified": True},
            artifact={"state": "listed"}, deployed_sha=SHA_B)
        self.assertEqual(rows[0]["eligibility"], expected)
        self.assertEqual(code, 0)

    def test_deployed_unavailable_is_reported_not_guessed(self):
        p1, p2, _ = self.patches()
        with p1, p2, mock.patch.object(center, "deployed",
                                       side_effect=ValueError("x")):
            code, out, _ = run(["commits", "--per-page", "2"],
                               github=self.github)
        self.assertEqual(code, 0)
        self.assertIn("unknown", out.splitlines()[1])

    def test_invalid_pagination_blocks_with_exit_2(self):
        code, out, _ = run(["commits", "--per-page", "0"], github=self.github)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["state"], "blocked")


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.scenario = fixtures.Scenario(receipt_state="failed")
        self.client = Recording(self.scenario.fake)

    def test_status_summarises_every_reader_without_writing(self):
        code, out, err = run(
            ["status", "--correlation-id", self.scenario.cid,
             "--operation-id", fx.OP,
             "--receipt-version-id", self.scenario.reference["version_id"],
             "--receipt-sha256", self.scenario.reference["receipt_sha256"]],
            closeout_client=self.client)
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(out)
        self.assertEqual(summary["schema"], control.SCHEMA)
        self.assertEqual(summary["latch"]["phase"], "reconciliation-required")
        self.assertEqual(summary["latch"]["generation"], fixtures.GEN)
        self.assertIn(summary["slot"]["state"], ("ready", "idle", "suspended"))
        self.assertEqual(len(summary["slot"]["sha256"]), 64)
        self.assertEqual(summary["ledger"]["state"], "absent")
        self.assertEqual(summary["claim"]["reason"], "recovery-claim-missing")
        self.assertEqual(summary["receipt"]["state"], "failed")
        self.assertEqual(summary["journal"]["state"], "not-supplied")
        self.assertEqual(self.scenario.fake.puts, [])
        self.assertLessEqual(set(self.client.calls), READ_ONLY)

    def test_status_reports_journal_from_host_recovery_evidence(self):
        recovery = {"schema": pull.HOST_RECOVERY_SCHEMA,
                    "correlation_id": self.scenario.cid,
                    "operation_id": fx.OP, "host_id": fx.HOST,
                    "journal_state": "rolled-back",
                    "installation_marker": "absent",
                    "current_release": "8" * 40 + "-" + "7" * 64,
                    "observed_at": "2026-12-17T11:20:00+00:00",
                    "observer": "operator-one"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "recovery.json"
            path.write_text(json.dumps(recovery), encoding="utf-8")
            code, out, _ = run(
                ["status", "--correlation-id", self.scenario.cid,
                 "--operation-id", fx.OP, "--host-recovery", str(path)],
                closeout_client=self.client)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["journal"]["journal_state"],
                         "rolled-back")

    def test_status_without_an_authenticated_client_blocks(self):
        code, out, _ = run(["status"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["reason"],
                         "authenticated-closeout-adapter-required")

    def test_write_calls_are_refused_by_the_read_only_guard(self):
        guarded = control.ReadOnlyClient(self.scenario.fake)
        for name in ("put_object", "delete_object", "copy_object",
                     "delete_objects", "put_object_acl"):
            with self.assertRaises(control.Blocked, msg=name):
                getattr(guarded, name)
        self.assertEqual(self.scenario.fake.puts, [])


class RollbackPlanTests(unittest.TestCase):
    def setUp(self):
        self.scenario = fixtures.Scenario(receipt_state="failed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        recovery = {"schema": pull.HOST_RECOVERY_SCHEMA,
                    "correlation_id": self.scenario.cid,
                    "operation_id": fx.OP, "host_id": fx.HOST,
                    "journal_state": "rolled-back",
                    "installation_marker": "absent",
                    "current_release": "8" * 40 + "-" + "7" * 64,
                    "observed_at": "2026-12-17T11:20:00+00:00",
                    "observer": "operator-one"}
        self.recovery_path = self.dir / "recovery.json"
        self.recovery_path.write_text(json.dumps(recovery), encoding="utf-8")
        self.plan_path = self.dir / "plan.json"
        self.plan_path.write_text(json.dumps(self.scenario.plan),
                                  encoding="utf-8")
        self.now = "2026-12-17T11:25:00+00:00"

    def argv(self, out, **overrides):
        values = {
            "--plan": str(self.plan_path), "--operation-id": fx.OP,
            "--receipt-state": "failed",
            "--receipt-version-id": self.scenario.reference["version_id"],
            "--receipt-sha256": self.scenario.reference["receipt_sha256"],
            "--host-recovery": str(self.recovery_path),
            "--successor-correlation-id": SUCCESSOR["correlation_id"],
            "--successor-request-sha256": SUCCESSOR["request_sha256"],
            "--now": self.now, "--out": str(out)}
        values.update(overrides)
        return ["rollback-plan"] + [x for pair in values.items() for x in pair]

    def test_prints_digest_and_writes_unsigned_record(self):
        out = self.dir / "record.json"
        client = Recording(self.scenario.fake)
        code, stdout, err = run(self.argv(out), closeout_client=client)
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(stdout)
        record = json.loads(out.read_text(encoding="utf-8"))
        current = latch.DispatchLatch(self.scenario.fake).inspect()
        expected, digest = pull.build_rollback_release(
            plan=self.scenario.plan, operation_id=fx.OP, latch_claim=current,
            receipt_state="failed", receipt_reference=self.scenario.reference,
            host_recovery=json.loads(self.recovery_path.read_text("utf-8")),
            successor=SUCCESSOR,
            now=control.parse_now(self.now))
        self.assertEqual(record, expected)
        self.assertEqual(summary["payload_sha256"], digest)
        self.assertEqual(digest, dual.payload_sha256(record))
        self.assertIs(summary["signed"], False)
        self.assertEqual(summary["out"], str(out))

    def test_never_signs_and_never_writes_s3(self):
        out = self.dir / "record.json"
        client = Recording(self.scenario.fake)
        code, stdout, _ = run(self.argv(out), closeout_client=client)
        self.assertEqual(code, 0)
        self.assertEqual(self.scenario.fake.puts, [])
        self.assertLessEqual(set(client.calls), READ_ONLY)
        record = json.loads(out.read_text(encoding="utf-8"))
        self.assertNotIn("owner_approval", record)
        self.assertNotIn("verifier_approval", record)
        self.assertNotIn("signature_b64", out.read_text(encoding="utf-8"))
        self.assertNotIn("signature_b64", stdout)
        with mock.patch.object(dual, "signing_message",
                               side_effect=AssertionError("signed")):
            code, _, _ = run(self.argv(self.dir / "again.json"),
                             closeout_client=client)
        self.assertEqual(code, 0)

    def test_output_is_byte_deterministic(self):
        first, second = self.dir / "one.json", self.dir / "two.json"
        _, out1, _ = run(self.argv(first),
                         closeout_client=Recording(self.scenario.fake))
        _, out2, _ = run(self.argv(second),
                         closeout_client=Recording(self.scenario.fake))
        self.assertEqual(first.read_bytes(), second.read_bytes())
        digests = (json.loads(out1)["payload_sha256"],
                   json.loads(out2)["payload_sha256"])
        self.assertEqual(digests[0], digests[1])

    def test_existing_output_is_never_overwritten(self):
        out = self.dir / "record.json"
        out.write_text("keep", encoding="utf-8")
        code, stdout, _ = run(self.argv(out),
                              closeout_client=Recording(self.scenario.fake))
        self.assertEqual(code, 2)
        self.assertEqual(out.read_text(encoding="utf-8"), "keep")
        self.assertEqual(json.loads(stdout)["state"], "blocked")

    def test_invalid_host_recovery_blocks_and_writes_nothing(self):
        bad = json.loads(self.recovery_path.read_text("utf-8"))
        bad["installation_marker"] = "present"
        self.recovery_path.write_text(json.dumps(bad), encoding="utf-8")
        out = self.dir / "record.json"
        code, stdout, _ = run(self.argv(out),
                              closeout_client=Recording(self.scenario.fake))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout)["reason"], "host-recovery-invalid")
        self.assertFalse(out.exists())

    def test_naive_now_is_rejected(self):
        out = self.dir / "record.json"
        code, _, _ = run(self.argv(out, **{"--now": "2026-12-17T11:25:00"}),
                         closeout_client=Recording(self.scenario.fake))
        self.assertEqual(code, 2)
        self.assertFalse(out.exists())


def install_fixture(case):
    """Reuse the install-prepare fixture (files in a temp dir, fake verify)."""
    import test_a12_install_prepare as prep
    base = prep.PrepareTests("test_missing_signed_approval")
    base.setUp()
    case.addCleanup(base.doCleanups)
    return prep, base


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.prep, self.base = install_fixture(self)
        self.out = self.base.root / "out"
        self.base.write("grant", {"case_pin": self.prep.CASE})

    def argv(self, *, omit=(), extra=()):
        flags = {"plan": "plan", "approval": "signed", "grant": "grant",
                 "staging": "staging", "request": "request",
                 "registry": "registry", "owner-act": "owner-act",
                 "latch": "latch"}
        argv = ["deploy", "--operation", "install"]
        for flag, name in flags.items():
            if flag not in omit:
                argv += ["--" + flag, str(self.base.path(name))]
        return argv + ["--out", str(self.out), "--json"] + list(extra)

    def reference(self):
        code, _, err = self.base.run_cli()
        self.assertEqual((code, err), (0, ""))
        return self.base.output.read_bytes()

    def test_install_happy_path_reuses_the_preparer_bundle(self):
        expected = self.reference()
        code, stdout, err = run(self.argv())
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(stdout)
        self.assertEqual((self.out / "bundle.json").read_bytes(), expected)
        self.assertEqual(
            (self.out / "bundle.b64").read_text("ascii").strip(),
            __import__("base64").b64encode(expected).decode("ascii"))
        self.assertEqual(summary["operation"], "install")
        self.assertEqual(summary["sha"], "a" * 40)
        self.assertEqual(summary["sequence"], self.base.op["sequence"])
        self.assertEqual(summary["pins"], self.base.pins)
        self.assertIs(summary["executed"], False)
        self.assertIn("NOT EXECUTED", summary["next_label"])
        self.assertTrue(summary["next"].startswith(
            "python scripts/bakata_ops_pull_entry.py "))
        self.assertIn("--operation install", summary["next"])
        self.assertIn(str(self.out / "bundle.json"), summary["next"])

    def test_without_out_prints_bundle_and_base64(self):
        argv = [x for x in self.argv() if x not in ("--out", str(self.out))]
        code, stdout, _ = run(argv)
        summary = json.loads(stdout)
        self.assertEqual(code, 0)
        self.assertEqual(summary["bundle"] + "\n",
                         self.reference().decode("ascii"))
        self.assertFalse(self.out.exists())

    def refused(self, reason, argv):
        before = self.base.snapshot()
        code, stdout, _ = run(argv)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout),
                         {"reason": reason, "state": "blocked"})
        self.assertEqual(self.base.snapshot(), before)
        self.assertFalse(self.out.exists())

    def test_missing_approval_is_refused_before_writing(self):
        self.refused("approval-required", self.argv(omit=("approval",)))

    def test_missing_grant_is_refused_before_writing(self):
        self.refused("grant-required", self.argv(omit=("grant",)))

    def test_plan_mismatch_is_refused_before_writing(self):
        self.base.write("plan", self.prep.fixtures.plan(artifact_id=12))
        self.refused("plan-pin-mismatch", self.argv())

    def test_existing_out_files_are_never_overwritten(self):
        self.out.mkdir()
        (self.out / "bundle.json").write_text("keep", encoding="utf-8")
        code, stdout, _ = run(self.argv())
        self.assertEqual(code, 2)
        self.assertEqual((self.out / "bundle.json").read_text("utf-8"), "keep")
        self.assertFalse((self.out / "bundle.b64").exists())

    def test_output_is_deterministic(self):
        first = run(self.argv())
        self.out = self.base.root / "out2"
        second = run(self.argv())
        self.assertEqual(first[0], second[0])
        self.assertEqual(
            (self.base.root / "out" / "bundle.json").read_bytes(),
            (self.out / "bundle.json").read_bytes())
        one, two = json.loads(first[1]), json.loads(second[1])
        for key in ("out", "next"):
            one.pop(key), two.pop(key)
        self.assertEqual(one, two)

    def test_no_s3_write_no_signing_no_dispatch(self):
        import bakata_ops_pull_entry as entry
        import owner_sign_host_approval as signer
        forbidden = AssertionError("deploy must stay offline and unsigned")
        with (mock.patch.object(control, "ReadOnlyClient",
                                side_effect=forbidden) as client,
              mock.patch.object(control.closeout, "closeout_session",
                                side_effect=forbidden) as session,
              mock.patch.object(entry, "boto3_session_factory",
                                side_effect=forbidden) as aws,
              mock.patch.object(entry, "execute_install",
                                side_effect=forbidden) as send,
              mock.patch.object(signer, "build_signed_approval",
                                side_effect=forbidden) as sign,
              mock.patch.object(signer.key_ceremony, "open_custody",
                                side_effect=forbidden) as custody):
            code, _, _ = run(self.argv())
        self.assertEqual(code, 0)
        for check in (client, session, aws, send, sign, custody):
            check.assert_not_called()

    def test_stage_uses_the_stage_preparer_and_requires_its_inputs(self):
        import a12_stage_prepare
        base = self.base
        sub = self.prep.fixtures.SUB
        seen = []

        def fake_main(argv):
            seen.append(list(argv))
            out = Path(argv[argv.index("--output") + 1])
            bundle = {"owner_act": {}, "signed_approval": {
                "approval": {"owner_sub": sub}},
                "staging": self.prep.fixtures.STAGING,
                "operation_id": "d" * 64, "nonce": "e" * 64,
                "host_epoch": 1, "sequence": 7,
                "not_before": "x", "claim_before": "y"}
            out.write_bytes(json.dumps(bundle, sort_keys=True).encode() + b"\n")
            return 0
        names = ("fixture", "auxiliary", "migration-policy",
                 "executor-package", "identity")
        argv = ["deploy", "--operation", "stage", "--plan",
                str(base.path("plan")), "--approval", str(base.path("signed")),
                "--staging", str(base.path("staging")), "--out", str(self.out),
                "--json"]
        for name in names:
            argv += ["--" + name, str(base.path("latch"))]
        with mock.patch.object(a12_stage_prepare, "main", fake_main):
            code, stdout, err = run(argv)
            self.assertEqual((code, err), (0, ""))
            summary = json.loads(stdout)
            self.assertEqual(summary["operation"], "stage")
            self.assertEqual(summary["sequence"], 7)
            self.assertEqual(summary["pins"], self.prep.fixtures.STAGING)
            self.assertEqual(seen[0][0], "bundle")
            self.assertIn("--operation stage", summary["next"])
            self.assertIn("--owner-sub " + sub, summary["next"])
            for name in names:
                argv2 = list(argv)
                i = argv2.index("--" + name)
                del argv2[i:i + 2]
                argv2[argv2.index(str(self.out))] = str(base.root / "o2")
                code, stdout, _ = run(argv2)
                self.assertEqual(code, 2, name)
                self.assertEqual(json.loads(stdout)["reason"],
                                 name + "-required")
            code, stdout, _ = run(argv + ["--grant", str(base.path("grant"))])
            self.assertEqual(json.loads(stdout)["reason"],
                             "grant-not-applicable-to-stage")


class RevertTests(unittest.TestCase):
    def setUp(self):
        self.prep, self.base = install_fixture(self)
        self.rt = fixtures.RollbackReleaseTests(
            "test_failed_install_is_released_for_exactly_one_rollback_request")
        self.rt.setUp()
        self.scenario = fixtures.Scenario(receipt_state="failed")
        self.release, self.evidence, plan2, pin2 = self.rt.prepare(
            self.scenario, recovery=self.rt.recovery(
                self.scenario, host_id=self.prep.hp.HOST_ID))
        self.pin = plan2["correlation_id"] + ":" + pin2["request_sha256"]
        base = self.base
        self.out = base.root / "out"
        base.write("evidence", self.evidence)
        base.write("release", self.release)
        base.write("predecessor-plan", self.scenario.plan)
        base.write("predecessor-latch",
                   latch.DispatchLatch(self.scenario.fake).inspect())
        base.write("pinned", self.rt.pinned())
        base.write("grant", {"rollback": {
            "predecessor_correlation_id": self.scenario.plan["correlation_id"],
            "intake_version_id": "intake-version"}})
        self.now = "2026-12-17T11:40:00+00:00"

    def argv(self, *, omit=(), **overrides):
        base = self.base
        values = {"host-recovery": base.path("evidence"),
                  "successor-pin": self.pin,
                  "release": base.path("release"),
                  "grant": base.path("grant"),
                  "predecessor-plan": base.path("predecessor-plan"),
                  "predecessor-latch": base.path("predecessor-latch"),
                  "pinned-keys": base.path("pinned"), "now": self.now,
                  "plan": base.path("plan"), "approval": base.path("signed"),
                  "staging": base.path("staging"),
                  "request": base.path("request"),
                  "registry": base.path("registry"),
                  "owner-act": base.path("owner-act"),
                  "latch": base.path("latch"), "out": self.out}
        values.update(overrides)
        argv = ["revert"]
        for flag, value in values.items():
            if flag not in omit:
                argv += ["--" + flag, str(value)]
        return argv + ["--json"]

    def refused(self, reason, argv):
        before = self.base.snapshot()
        code, stdout, _ = run(argv)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout),
                         {"reason": reason, "state": "blocked"})
        self.assertEqual(self.base.snapshot(), before)
        self.assertFalse(self.out.exists())

    def test_happy_path_verifies_the_release_and_assembles_the_bundle(self):
        code, stdout, err = run(self.argv())
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(stdout)
        self.assertEqual(summary["operation"], "install-rollback")
        self.assertEqual(summary["release_payload_sha256"],
                         dual.payload_sha256(pull.rollback_payload(
                             self.release)))
        bundle = json.loads((self.out / "bundle.json").read_text("ascii"))
        self.assertEqual(bundle["rollback"]["intake_version_id"],
                         "intake-version")
        self.assertIs(summary["executed"], False)
        self.assertIn("NOT EXECUTED", summary["next_label"])
        self.assertIn("--operation install", summary["next"])
        self.assertTrue((self.out / "bundle.b64").exists())

    def test_output_is_deterministic(self):
        first = run(self.argv())
        self.out = self.base.root / "out2"
        second = run(self.argv(out=self.out))
        self.assertEqual((first[0], second[0]), (0, 0))
        self.assertEqual((self.base.root / "out/bundle.json").read_bytes(),
                         (self.out / "bundle.json").read_bytes())

    def test_unsigned_release_is_refused(self):
        for key in ("owner_approval", "verifier_approval"):
            release = dict(self.release)
            del release[key]
            self.base.write("release", release)
            self.refused("release-not-signed", self.argv())

    def test_missing_grant_is_refused(self):
        self.refused("grant-required", self.argv(omit=("grant",)))
        self.base.write("grant", {"rollback": {}})
        self.refused("rollback-grant-required", self.argv())

    def test_evidence_mismatch_is_refused(self):
        evidence = dict(self.evidence, observer="operator-two")
        self.base.write("evidence", evidence)
        self.refused("release-mismatch", self.argv())
        self.base.write("evidence", dict(self.evidence,
                                         correlation_id="1" * 64))
        self.refused("host-recovery-invalid", self.argv())

    def test_successor_pin_mismatch_is_refused(self):
        self.pin = "1" * 64 + ":" + self.pin.split(":")[1]
        self.refused("release-mismatch", self.argv())
        self.refused("successor-pin-invalid",
                     self.argv(**{"successor-pin": "nonsense"}))

    def test_wrong_keys_are_refused(self):
        other = fixtures.RollbackReleaseTests(
            "test_failed_install_is_released_for_exactly_one_rollback_request")
        other.setUp()
        self.base.write("pinned", other.pinned())
        before = self.base.snapshot()
        code, stdout, _ = run(self.argv())
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout)["state"], "blocked")
        self.assertEqual(self.base.snapshot(), before)
        self.assertFalse(self.out.exists())

    def test_no_s3_no_signing_no_dispatch(self):
        import bakata_ops_pull_entry as entry
        import owner_sign_host_approval as signer
        forbidden = AssertionError("revert must stay offline and unsigned")
        with (mock.patch.object(control, "ReadOnlyClient",
                                side_effect=forbidden) as client,
              mock.patch.object(control.closeout, "closeout_session",
                                side_effect=forbidden) as session,
              mock.patch.object(entry, "boto3_session_factory",
                                side_effect=forbidden) as aws,
              mock.patch.object(entry, "execute_install",
                                side_effect=forbidden) as send,
              mock.patch.object(signer, "build_signed_approval",
                                side_effect=forbidden) as sign):
            code, _, _ = run(self.argv())
        self.assertEqual(code, 0)
        for check in (client, session, aws, send, sign):
            check.assert_not_called()


class PreserveTests(unittest.TestCase):
    def test_recovery_status_cli_keeps_its_contract(self):
        import bakata_ops_recovery as recovery
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = recovery.main(["status", "--correlation-id", "f" * 64])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue()),
                         {"reason": "authenticated-recovery-adapter-required",
                          "state": "blocked"})


if __name__ == "__main__":
    unittest.main()
