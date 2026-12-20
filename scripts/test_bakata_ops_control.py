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
