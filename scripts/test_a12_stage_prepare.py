#!/usr/bin/env python3
"""Offline CLI behavior tests for the A12-8 preparation path."""
import contextlib
import datetime as dt
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
for directory in ("infra/ops-control", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / directory))

TARGET_ENV = "BAKATA_HOST_AGENT_SANDBOX_TARGET"
TARGET = {
    "schema": "bakata-host-agent-sandbox-target-v1", "account": "111111111111",
    "bucket": "bakata-sbx-stage-test", "host_id": "bakata-sbx-stage-node",
    "role_suffix": "SbxStage", "slot_writer_role_name": "bakata-sbx-stage-writer",
    "approval_publisher_role_name": "bakata-sbx-stage-approval",
}
NOW = dt.datetime(2026, 12, 16, 12, tzinfo=dt.timezone.utc)


def dump(path, row):
    path.write_text(json.dumps(row), encoding="utf-8")
    return path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def setUpModule():
    global hp, bpr, provenance_tests, stage_tests, layer, channel, signer
    temp = tempfile.TemporaryDirectory(prefix="a12-stage-target-")
    unittest.addModuleCleanup(temp.cleanup)
    global target_file
    target_file = dump(Path(temp.name) / "target.json", TARGET)
    env = patch.dict(os.environ, {TARGET_ENV: str(target_file)})
    env.start()
    unittest.addModuleCleanup(env.stop)
    import release_host_pull as hp
    import bpr_provenance as bpr
    import test_bpr_provenance as provenance_tests
    import test_bci_host_agent as stage_tests
    import bakata_candidate_runtime_layer as layer
    import test_bci_host_pull_e2e_integral as channel
    import owner_sign_host_approval as signer


class StagePrepareTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="a12-stage-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.addCleanup(setattr, tempfile, "tempdir", tempfile.tempdir)
        tempfile.tempdir = temporary.name

        sha = "a" * 40
        from bci_topology import MANIFEST, WORKFLOW
        artifact = provenance_tests.BprProvenanceTests()
        import bpr_qa_artifact as first_party
        files = {name: b"first-party fixture\n" for name in first_party.REQUIRED}
        manifest = first_party.canonical(first_party._manifest(sha, files))
        inner = stage_tests.zip_payload(
            sorted({**files, first_party.MANIFEST: manifest}.items()))
        artifact.provenance = {
            "schema": bpr.PROVENANCE_SCHEMA, "repository": bpr.REPOSITORY,
            "source_commit": sha,
            "builder": {"workflow": bpr.PUBLISH_WORKFLOW, "run_id": 7001,
                        "run_attempt": 2, "commit": sha},
            "ci": {"workflow": bpr.CI_WORKFLOW, "run_id": 6001,
                   "run_attempt": 1, "source_commit": sha},
            "artifact": {"name": "bakata-release.zip", "sha256": digest(inner),
                         "manifest_sha256": digest(manifest), "file_count": len(files),
                         "scope": "first-party-wordpress-code-only"},
        }
        raw = artifact.make_bundle(release_bytes=inner)
        def workflow(path, run_id, attempt, event):
            return {"path": path + "@refs/heads/main", "id": run_id,
                    "run_attempt": attempt, "head_sha": sha, "head_branch": "main",
                    "event": event, "status": "completed", "conclusion": "success",
                    "repository": {"full_name": bpr.REPOSITORY}}

        self.metadata = {
            "repository": bpr.REPOSITORY,
            "source_is_main_ancestor": True,
            "builder_run": workflow(bpr.PUBLISH_WORKFLOW, 7001, 2, "workflow_dispatch"),
            "ci_runs": [dict(workflow(bpr.CI_WORKFLOW, 6001, 1, "push"), run_number=9)],
            "ci_jobs": {"6001:1": [
                {"name": name, "status": "completed", "conclusion": "success"}
                for name in sorted(bpr.REQUIRED_CI_JOBS)]},
            "source": {
                endpoint: provenance_tests.fixture_source(endpoint, sha)
                for endpoint in (f"contents/{WORKFLOW}?ref={sha}",
                                 f"contents/{MANIFEST}?ref={sha}")
            },
            "artifacts": [{"path": "handoff.zip", "remote_artifact": {
                "id": 8001, "name": f"bpr-release-{sha}-7001-2",
                "expired": False, "size_in_bytes": len(raw),
                "digest": "sha256:" + digest(raw), "workflow_run": {"id": 7001},
            }}],
        }
        (self.root / "handoff.zip").write_bytes(raw)
        self.fixture = dump(self.root / "fixture.json", self.metadata)
        self.plan = channel.deploy_plan(stage_tests.stage_parameters(
            sha=sha, bpr_artifact_id=8001, bpr_artifact_digest=digest(raw),
            bpr_run_id=7001, bpr_run_attempt=2, ci_run_id=6001, ci_run_attempt=1))
        self.plan_path = dump(self.root / "plan.json", self.plan)
        self.font_dir = self.root / "fonts"
        self.font_dir.mkdir()
        fonts = {"test.woff2": digest(b"reviewed font fixture")}
        (self.font_dir / "test.woff2").write_bytes(b"reviewed font fixture")
        override = patch.object(layer, "FONTS", fonts)
        override.start()
        self.addCleanup(override.stop)
        import bakata_prod_upstream as pins
        override = patch.object(pins, "AUXILIARY_MANIFEST_SHA256",
                                digest(b"reviewed auxiliary fixture"))
        override.start()
        self.addCleanup(override.stop)
        self.identity = dump(self.root / "identity.json", {
            "operation_id": "1" * 64, "nonce": "2" * 64,
            "host_epoch": 1, "sequence": 1, "owner_sub": channel.OWNER,
            "authorization": hp.center.PROD_AUTHORIZATION,
            "not_before": NOW.isoformat(), "approved_at": NOW.isoformat(),
            "claim_before": (NOW + dt.timedelta(minutes=5)).isoformat(),
        })

    def cli(self, command, output, *extra):
        try:
            module = importlib.import_module("a12_stage_prepare")
        except ModuleNotFoundError as exc:
            if exc.name != "a12_stage_prepare":
                raise
            self.fail("CLI absent: a12_stage_prepare.py")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main([command, "--plan", str(self.plan_path),
                                "--fixture", str(self.fixture), "--auxiliary", str(self.font_dir),
                                "--output", str(output), *map(str, extra)])
        return code, out.getvalue(), err.getvalue()

    def render(self, name):
        output = self.root / name
        code, stdout, stderr = self.cli("render", output)
        self.assertEqual((code, stderr), (0, ""))
        raw = (output / "composite.zip").read_bytes()
        manifest = (output / "runtime-manifest.json").read_bytes()
        measurements = {"composite_digest": digest(raw), "composite_bytes": len(raw),
                        "manifest_digest": digest(manifest)}
        self.assertEqual(stdout, json.dumps(measurements, sort_keys=True) + "\n")
        self.assertEqual(sorted(p.name for p in output.iterdir()),
                         ["composite.zip", "runtime-manifest.json"])
        return raw, manifest, measurements

    def reject(self, command, reason, *extra):
        output = self.root / "must-not-exist"
        before = {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                  for p in self.root.rglob("*")}
        self.assertEqual(self.cli(command, output, *extra),
                         (2, "", "refused: " + reason + "\n"))
        self.assertEqual({p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                          for p in self.root.rglob("*")}, before)

    def reviewed(self, measurements, version, harness):
        policy = harness.write_policy(dict(measurements))
        pins = dict(measurements, composite_version=version,
                    migration_policy_digest=digest(policy),
                    executor_package_digest=harness.package_digest)
        policy_path = harness.policy_root / (measurements["manifest_digest"] + ".json")
        pins_path = dump(self.root / "pins.json", pins)
        return pins, pins_path, ("--pins", pins_path, "--identity", self.identity,
                                 "--migration-policy", policy_path,
                                 "--executor-package", harness.package)

    def test_render_deterministically(self):
        self.assertEqual(self.render("first"), self.render("second"))

    def test_refuses_zero_and_two_candidates(self):
        candidate = self.metadata["artifacts"][0]
        for count in (0, 2):
            with self.subTest(count=count):
                self.metadata["artifacts"] = [candidate] * count
                dump(self.fixture, self.metadata)
                self.reject("render", "exactly-one-candidate-required")

    def test_refuses_absent_or_non_sandbox_transport(self):
        with patch.dict(os.environ):
            os.environ.pop(TARGET_ENV, None)
            self.reject("render", "sandbox-target-required")
        unsafe = dump(self.root / "prod.json", dict(TARGET, bucket=hp.PROD_BUCKET))
        with patch.dict(os.environ, {TARGET_ENV: str(unsafe)}):
            self.reject("render", "sandbox-target-required")

    def test_refuses_provenance_mismatch(self):
        self.metadata["builder_run"]["head_sha"] = "b" * 40
        dump(self.fixture, self.metadata)
        self.reject("render", "provenance-run-binding-mismatch")

    def test_refuses_plan_pin_mismatch(self):
        self.metadata["artifacts"][0]["remote_artifact"]["id"] = 8002
        dump(self.fixture, self.metadata)
        self.reject("render", "verified-artifact-plan-mismatch")
        self.plan["selected_artifact_pin"]["github_artifact_id"] = 8002
        dump(self.plan_path, self.plan)
        self.reject("render", "plan-artifact-pin-mismatch")

    def test_refuses_absent_or_mismatched_reviewed_pins(self):
        self.reject("request", "reviewed-staging-pins-required", "--identity", self.identity)
        self.reject("bundle", "reviewed-staging-pins-required", "--identity", self.identity)
        _, _, measurements = self.render("render")
        harness = stage_tests.StageHarness(self)
        self.addCleanup(shutil.rmtree, harness.root)
        pins, path, flags = self.reviewed(measurements, "version-reviewed", harness)
        for key in ("composite_digest", "composite_bytes", "manifest_digest",
                    "migration_policy_digest", "executor_package_digest"):
            with self.subTest(key=key):
                dump(path, dict(pins, **{key: 1 if key == "composite_bytes" else "0" * 64}))
                self.reject("request", "staging-pin-mismatch:" + key, *flags)
        dump(path, dict(pins, composite_version=""))
        self.reject("request", "invalid-composite-version", *flags)

    def test_bundle_round_trips_with_sandbox_fake_s3(self):
        from bakata_ops_pull_entry import execute, load_bundle
        from test_bci_host_agent_ed25519 import key_id, owner_fixture_key, owner_fixture_registry
        raw, manifest, measurements = self.render("render")
        harness = stage_tests.StageHarness(self)
        self.addCleanup(shutil.rmtree, harness.root)
        s3 = harness.s3 = channel.VersionedS3()
        key = stage_tests.slot.artifact_key(TARGET["host_id"], digest(raw))
        published = s3.put_object(
            Bucket=TARGET["bucket"], Key=key, Body=raw,
            ContentType="application/zip", ServerSideEncryption="AES256")
        pins, pins_path, flags = self.reviewed(measurements, published["VersionId"], harness)
        request_path = self.root / "request.json"
        self.assertEqual(self.cli("request", request_path, *flags), (0, "", ""))
        request = json.loads(request_path.read_bytes())
        self.assertEqual(set(request), {"operation", "approval"})
        private = owner_fixture_key()  # Ephemeral in-memory test identity only.
        signed = signer.build_signed_approval(
            **request, private=private, key_id=key_id(signer.CUSTODY_PURPOSE, private))
        signer.prove(signed, operation=request["operation"],
                     registry_raw=owner_fixture_registry(), now=NOW)
        signed_path = dump(self.root / "signed.json", signed)
        dump(pins_path, dict(pins, composite_version="other-version"))
        self.reject("bundle", "approval-operation-mismatch", *flags, "--signed", signed_path)
        dump(pins_path, pins)
        bundle_path = self.root / "bundle.json"
        self.assertEqual(self.cli("bundle", bundle_path, *flags, "--signed", signed_path),
                         (0, "", ""))
        bundle = load_bundle(bundle_path)
        self.assertEqual(bundle["staging"], pins)
        self.assertEqual(bundle["signed_approval"], signed)
        self.assertEqual(self.plan["target"], "production")
        slot = hp.SlotProjection(s3, role=hp.SLOT_WRITER_ROLE)
        row = execute(
            plan=self.plan, bundle=bundle, owner_sub=channel.OWNER,
            dispatch_input=True, bco_dispatch_enabled="true", now=NOW,
            slot=slot,
            approval=hp.OwnerApprovalPublisher(s3, role=hp.APPROVAL_WRITER_ROLE))
        self.assertEqual(row["state"], "dispatched")
        self.assertFalse(row["ssm_invoked"])
        executor = harness.executor(bucket=TARGET["bucket"], owner=TARGET["account"])
        # The existing harness models a predecessor and the policy/package custody.
        executor.host_id = TARGET["host_id"]
        ready = slot.read()
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["row"]["parameters"], request["operation"]["parameters"])
        prepared = executor.prepare(ready["row"])
        self.addCleanup(executor.discard, prepared)
        self.assertEqual(prepared.manifest_raw, manifest)
        self.assertEqual(s3.gets[-1]["VersionId"], published["VersionId"])
        self.assertEqual(s3.gets[-1]["Key"], key)
        self.assertEqual({call["Bucket"] for call in s3.puts + s3.gets}, {TARGET["bucket"]})
        self.assertFalse(harness.current.exists())


if __name__ == "__main__":
    unittest.main()
