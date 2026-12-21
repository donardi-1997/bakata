"""Offline sandbox first-install contract; only synthetic keys and fake S3."""
import datetime as dt
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_bakata_ops_host_pull as f
import test_bci_host_agent_ed25519 as e
import bakata_ops_pull_entry as entry
import release_dual_approval as dual
from owner_sign_approval import build_row

hp, api, latch = f.hp, f.api, f.release_dispatch_latch
TARGET = hp.parse_sandbox_target(b"""{
    "schema":"bakata-host-agent-sandbox-target-v1",
    "account":"123456789012","bucket":"bakata-sbx-test-bucket",
    "host_id":"bakata-sbx-test-host","role_suffix":"SbxTest",
    "slot_writer_role_name":"bakata-sbx-test-slot",
    "approval_publisher_role_name":"bakata-sbx-test-approval"
}""")


class S3(f.FakeS3):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.reject_intent = False

    def get_object(self, **kw):
        self.calls.append(("get", kw))
        return super().get_object(**kw)

    def put_object(self, **kw):
        self.calls.append(("put", kw))
        if self.reject_intent and kw["Key"] == latch.KEY:
            raise f._Conflict()
        return super().put_object(**kw)

    def list_object_versions(self, **kw):
        self.calls.append(("list", kw))
        self.assert_absent(kw["Prefix"])
        return {"IsTruncated": False, "Prefix": kw["Prefix"]}

    def assert_absent(self, prefix):
        if any(key.startswith(prefix) for key in self.versions):
            raise AssertionError("cannot prove absence")


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.s3 = S3()
        self.plan = f.plan()
        self.install = f.core(
            kind=hp.RELEASE_INSTALL, operation_id=f.INSTALL_OP,
            nonce=f.INSTALL_NONCE, sequence=2)
        self.pins = dict(sha=f.SHA, target="production", ci_run=5, ci_attempt=2,
                         publisher_run=7, publisher_attempt=1, artifact_id=11,
                         github_digest="sha256:" + "c" * 64)

    def select(self):
        for module, changes in (
                (hp, dict(TARGET=TARGET, ACCOUNT=TARGET.account, BUCKET=TARGET.bucket,
                          HOST_ID=TARGET.host_id,
                          SLOT_KEY=f"observability/host-agent/{TARGET.host_id}/slot.json",
                          PREFIX=f"observability/host-agent/{TARGET.host_id}/")),
                (e.slot, dict(BUCKET=TARGET.bucket))):
            ctx = patch.multiple(module, **changes)
            ctx.start()
            self.addCleanup(ctx.stop)

    def workers(self):
        return entry.build_workers(self.factory, enabled=True)

    def factory(self, role, name, **kwargs):
        class Session:
            def client(inner, service):
                self.assertEqual(service, "s3")
                return self.s3
        return Session()

    def prepare(self):
        self.select()
        self.work = self.workers()
        self.storage = api.S3Requests(self.s3, bucket=TARGET.bucket, owner=TARGET.account)
        reserved = entry.execute_sandbox_reserve(
            pins=self.pins, owner_sub=f.SUB, run_id=31, run_attempt=1,
            storage=self.storage, latch=self.work.latch, now=f.NOW)
        self.claim = reserved["latch"]
        self.version = reserved["intake_version_id"]
        self.install = f.core(
            kind=hp.RELEASE_INSTALL, operation_id=f.INSTALL_OP,
            nonce=f.INSTALL_NONCE, sequence=2)
        stage = entry.execute(plan=self.plan, bundle=self.bundle(f.core()),
                              **self.dispatch_args())
        self.assertEqual(stage["state"], "dispatched")
        self.keys = {role: e.Ed25519PrivateKey.generate() for role in ("owner", "verifier")}
        self.entries = {role: e.entry(purpose, self.keys[role], not_before=0,
                                      not_after=4102444800)
                        for role, purpose in (("owner", "owner-authorization"),
                                              ("verifier", "verifier-attestation"))}
        self.fingerprints = {
            role: hashlib.sha256(key.public_key().public_bytes(
                e.Encoding.Raw, e.PublicFormat.Raw)).hexdigest()
            for role, key in self.keys.items()}
        from release_sandbox_grant import REVIEWED_FINGERPRINTS
        ctx = patch.dict(REVIEWED_FINGERPRINTS, self.fingerprints, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)

    def dispatch_args(self, now=f.NOW):
        return dict(owner_sub=f.SUB, dispatch_input=True, bco_dispatch_enabled="true",
                    slot=self.work.slot, approval=self.work.approval, now=now)

    def bundle(self, operation, pins=None):
        act = f.owner_act(self.plan, operation)
        return dict(owner_act=act, staging=f.STAGING,
                    signed_approval=e.signed_approval(
                        operation, hp.build_approval(operation, act), install_pins=pins),
                    **{key: operation[key] for key in
                       ("operation_id", "nonce", "host_epoch", "sequence",
                        "not_before", "claim_before")})

    def trust(self, *, entries=None, offset=0, signer=None):
        entries = self.entries if entries is None else entries
        now = int(f.NOW.timestamp())
        registry = e.registry(list(entries.values()), updated_at=now - 10)
        anchor = e.anchor(signer or self.keys["owner"], entries["owner"]["key_id"],
                          1, "d" * 64, hashlib.sha256(registry).hexdigest(),
                          now + offset, e.ed.GENESIS)
        return registry, anchor, None

    def proof(self, *, changes=None, purpose=None, repeated_key=False, repeated_id=False):
        import release_sandbox_grant as grant
        payload = grant.build_payload(target=TARGET, operation=self.install,
                                      latch=self.claim, intake_version_id=self.version)
        payload.update(changes or {})
        approvals = {}
        for role in ("owner", "verifier"):
            source = "owner" if repeated_key and role == "verifier" else role
            approvals[role] = build_row(
                payload=payload, role=role,
                purpose=(purpose or {}).get(role, "sandbox-first-install-" + role),
                private=self.keys[source], key_id=self.entries[source]["key_id"],
                signer_id=grant.key_signer_id(
                    self.fingerprints["owner" if repeated_id else source]),
                signed_at=f.NOW.isoformat())
        return dict(payload=payload, **approvals)

    def install_bundle(self, proof, extra=None):
        pins = dict(latch_generation=1, latch_nonce=self.claim["row"]["nonce"],
                    reserve_pins=[self.claim["row"]["request_sha256"]])
        bundle = dict(self.bundle(self.install, pins), install_pins=pins, latch=self.claim)
        if proof is not None:
            bundle["sandbox_grant"] = proof
        bundle.update(extra or {})
        return bundle

    def install_with(self, proof, *, trust=None, writer=None, extra=None, now=f.NOW):
        return entry.execute_install(
            plan=self.plan, bundle=self.install_bundle(proof, extra),
            latch_writer=writer or self.work.latch,
            coordinator=None, rollback_store=None,
            sandbox_trust=self.trust() if trust is None else trust, **self.dispatch_args(now=now))

    def cli(self, root, operation, bundle, extras=(), *, output="output", dispatch="true"):
        data, plan, destination = (root / name for name in ("input", "plan", output))
        data.write_text(json.dumps(bundle), encoding="utf-8")
        plan.write_text(json.dumps(self.plan), encoding="utf-8")
        argv = ["--operation", operation, "--bundle", str(data), "--owner-sub", f.SUB,
                "--dispatch", dispatch, "--dispatch-enabled", "true",
                "--output", str(destination)]
        if operation != "sandbox-reserve":
            argv += ["--plan", str(plan)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = entry.main(argv + list(extras), session_factory=self.factory,
                              clock=lambda: f.NOW)
        return code, stdout.getvalue(), stderr.getvalue(), json.loads(destination.read_text())

    def assert_cli_blocked(self, actual, reason):
        expected = {"state": "blocked", "reason": reason}
        self.assertEqual(actual, (2, json.dumps(expected, sort_keys=True) + "\n", "", expected))

    def assert_no_write(self, reason, action):
        before = list(self.s3.puts), self.s3.version
        start = len(self.s3.calls)
        with self.assertRaisesRegex((hp.Rejected, entry.Blocked, latch.Blocked), "^" + reason + "$"):
            action()
        self.assertEqual((self.s3.puts, self.s3.version), before)
        self.assertNotIn("put", [name for name, _ in self.s3.calls[start:]])

    def test_intake_stage_and_install_only_write_sandbox_and_record_deviation(self):
        self.prepare()
        proof = self.proof()
        self.assertNotEqual(proof["owner"]["signer_id"], proof["verifier"]["signer_id"])
        result = self.install_with(proof)
        self.assertEqual(result["state"], "dispatched")
        self.assertEqual(result["sandbox_grant"]["deviation"], proof["payload"]["deviation"])
        self.assertFalse(result["sandbox_grant"]["independence_asserted"])
        row = self.work.latch.inspect()["row"]
        self.assertEqual((row["phase"], row["generation"], row["target"]),
                         ("send-intent", 1, "production"))
        self.assertGreater(len(self.s3.calls), 10)
        self.assertEqual({(kw["Bucket"], kw["ExpectedBucketOwner"])
                          for _, kw in self.s3.calls}, {(TARGET.bucket, TARGET.account)})
        self.assert_no_write("pull-reservation-latch-mismatch", lambda: self.install_with(proof))

    def test_default_storage_and_prod_shape(self):
        row = api.reservation(self.pins, f.SUB, f.NOW)
        self.assertEqual(api.S3Requests(self.s3).create(row), (row, True))
        self.assertEqual(api.S3Requests(self.s3).get(row["correlation_id"]), row)
        self.assertIsNone(latch.DispatchLatch(self.s3).inspect())
        raw = api._canonical(row)
        self.assertEqual(self.s3.calls, [
            ("put", dict(Bucket=api.BUCKET, ExpectedBucketOwner=api.ACCOUNT,
                         Key=api._key(row["correlation_id"]), Body=raw,
                         ContentType="application/json", ServerSideEncryption="AES256",
                         ChecksumAlgorithm="SHA256", ChecksumSHA256=api._checksum(raw),
                         IfNoneMatch="*")),
            ("get", dict(Bucket=api.BUCKET, ExpectedBucketOwner=api.ACCOUNT,
                         Key=api._key(row["correlation_id"]), ChecksumMode="ENABLED")),
            ("get", dict(Bucket=api.BUCKET, ExpectedBucketOwner=api.ACCOUNT,
                         Key=latch.KEY, ChecksumMode="ENABLED")),
            ("list", dict(Bucket=api.BUCKET, ExpectedBucketOwner=api.ACCOUNT,
                          Prefix=latch.KEY, MaxKeys=1)),
        ])
        variant = dict.fromkeys(entry.BUNDLE_FIELDS)
        variant.update(install_pins=dict.fromkeys(entry.INSTALL_PINS_FIELDS),
                       latch=dict.fromkeys(entry.INSTALL_LATCH_FIELDS),
                       sandbox_grant=dict(payload={}, owner={}, verifier={}))
        self.assertFalse(entry.install_bundle_shape(variant))
        self.assert_no_write("sandbox-target-required", lambda: entry.execute_sandbox_reserve(
            pins=self.pins, owner_sub=f.SUB, run_id=31, run_attempt=1,
            storage=api.S3Requests(self.s3), latch=latch.DispatchLatch(self.s3), now=f.NOW))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            before = list(self.s3.calls)
            self.assert_cli_blocked(self.cli(root, "install", variant), "invalid-bundle")
            self.assert_cli_blocked(
                self.cli(root, "sandbox-reserve", self.pins, ("--run-id", "31",
                         "--run-attempt", "1"), output="reserve"), "sandbox-target-required")
            self.assertEqual(self.s3.calls, before)

    def test_signed_cross_target_and_binding_changes_are_rejected_without_writes(self):
        self.prepare()
        for now in (f.START - dt.timedelta(seconds=1), f.END + dt.timedelta(seconds=1)):
            self.assert_no_write("operation-window-not-current",
                                 lambda: self.install_with(self.proof(), now=now))
        for field, value in (
                ("bucket", hp.PROD_BUCKET), ("bucket", "other-sandbox-bucket"),
                ("account", "999999999999"), ("host_id", hp.PROD_HOST_ID),
                ("host_id", "different-sandbox-host"), ("nonce", f.NONCE),
                ("operation_id", f.OP), ("sequence", 12), ("generation", 2),
                ("host_epoch", 3), ("latch_nonce", f.NONCE),
                ("run_id", 32), ("run_attempt", 2), ("intake_version_id", "other"),
                ("request_sha256", "b" * 64), ("parameters_sha256", "b" * 64),
                ("owner_fingerprint", "b" * 64), ("verifier_fingerprint", "b" * 64),
                ("claim_before", (f.NOW - dt.timedelta(seconds=1)).isoformat())):
            with self.subTest(field=field, value=value):
                self.assert_no_write("sandbox-grant-binding-mismatch", lambda: self.install_with(
                    self.proof(changes={field: value})))

    def test_grant_cardinality_and_store_fences(self):
        self.prepare()
        proof = self.proof()
        for name, keys in (("case_pin", entry.INSTALL_CASE_PIN_FIELDS),
                           ("rollback", entry.INSTALL_ROLLBACK_FIELDS)):
            alternative = {name: dict.fromkeys(keys)}
            for candidate in (None, proof):
                self.assert_no_write("invalid-bundle", lambda: self.install_with(
                    candidate, extra=alternative))
        self.assert_no_write("invalid-bundle", lambda: self.install_with(None))
        self.assert_no_write("sandbox-storage-target-mismatch", lambda: self.install_with(
            proof, writer=latch.DispatchLatch(self.s3)))
        self.assert_no_write("sandbox-storage-target-mismatch", lambda: entry.execute_sandbox_reserve(
            pins=self.pins, owner_sub=f.SUB, run_id=32, run_attempt=1,
            storage=api.S3Requests(self.s3), latch=self.work.latch, now=f.NOW))
        self.assert_no_write("sandbox-closeout-forbidden", lambda: self.work.latch.read_closeout(
            self.claim["row"]["correlation_id"]))
        with self.assertRaisesRegex(hp.TargetError, "field-invalid"):
            hp.parse_sandbox_target(json.dumps(dict(
                schema=hp.TARGET_SCHEMA, account=TARGET.account, bucket=hp.PROD_BUCKET,
                host_id=TARGET.host_id, role_suffix="SbxTest",
                slot_writer_role_name="bakata-sbx-test-slot",
                approval_publisher_role_name="bakata-sbx-test-approval")).encode())

    def test_approval_purpose_key_and_anchor_failures_are_no_write(self):
        self.prepare()
        proof = self.proof()
        for kwargs in (dict(purpose={"owner": dual.PURPOSE_RESERVE_OWNER}),
                       dict(purpose={"verifier": "rollback-release-verifier"}),
                       dict(repeated_key=True), dict(repeated_id=True)):
            with self.subTest(kwargs=kwargs):
                self.assert_no_write("sandbox-grant-unverified",
                                     lambda: self.install_with(self.proof(**kwargs)))
        for role in ("owner", "verifier"):
            for change in ({"revoked_at": int(f.NOW.timestamp())},
                           {"not_after": int(f.NOW.timestamp()) - 1}):
                entries = dict(self.entries, **{role: dict(self.entries[role], **change)})
                self.assert_no_write("sandbox-grant-unverified",
                                     lambda: self.install_with(proof, trust=self.trust(entries=entries)))
            purpose = self.entries[role]["purpose"]
            substitute = e.Ed25519PrivateKey.generate()
            entries = dict(self.entries, **{role: e.entry(purpose, substitute, not_before=0,
                                                          not_after=4102444800)})
            self.assert_no_write("sandbox-grant-unverified", lambda: self.install_with(
                proof, trust=self.trust(entries=entries, signer=substitute if role == "owner" else None)))
        for trust in (self.trust(offset=-86401), self.trust(signer=self.keys["verifier"])):
            self.assert_no_write("sandbox-grant-unverified", lambda: self.install_with(proof, trust=trust))

    def test_lost_latch_cas_never_publishes_approval_and_is_not_retried(self):
        self.prepare()
        self.s3.reject_intent = True
        before = self.s3.version
        first = len(self.s3.calls)
        result = self.install_with(self.proof())
        self.assertEqual((result["state"], result["reason"]),
                         ("reconciliation-required", "pull-intent-unverified"))
        self.assertEqual(self.s3.version, before)
        self.assertEqual([kw["Key"] for name, kw in self.s3.calls[first:] if name == "put"],
                         [latch.KEY])

    def test_cli_reserve_and_anchored_install(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.select()
            reserve_opts = ("--run-id", "31", "--run-attempt", "1")
            self.assert_cli_blocked(self.cli(
                root, "sandbox-reserve", self.pins, reserve_opts, dispatch="false"),
                "dispatch-disabled")
            self.assertEqual(self.s3.calls, [])
            code, out, err, reserve = self.cli(
                root, "sandbox-reserve", self.pins, reserve_opts, output="reserve")
            self.assertEqual((code, out, err), (0, json.dumps({
                "state": "reserved", "correlation_id": reserve["correlation_id"],
                "reason": None, "operation_id": None, "host_epoch": None, "sequence": None
            }, sort_keys=True) + "\n", ""))
            self.assertEqual(reserve["latch"]["row"]["phase"], "reserved")

            self.s3 = S3()
            self.prepare()
            registry, previous, _ = self.trust(offset=-1)
            anchor = e.anchor(self.keys["owner"], self.entries["owner"]["key_id"], 2,
                              "d" * 64, hashlib.sha256(registry).hexdigest(),
                              int(f.NOW.timestamp()), hashlib.sha256(previous).hexdigest())
            for name, raw in (("registry", registry), ("anchor", anchor), ("previous", previous)):
                (root / name).write_bytes(raw)
            bundle = self.install_bundle(self.proof())
            opts = ("--registry", str(root / "registry"), "--anchor", str(root / "anchor"))
            before = list(self.s3.puts), self.s3.version
            self.assert_cli_blocked(self.cli(
                root, "install", bundle, output="no-trust"), "sandbox-grant-trust-required")
            self.assert_cli_blocked(self.cli(
                root, "install", bundle, opts, output="no-previous"), "sandbox-grant-unverified")
            self.assertEqual((self.s3.puts, self.s3.version), before)
            code, out, err, result = self.cli(root, "install", bundle,
                opts + ("--previous-anchor", str(root / "previous")), output="install")
            self.assertEqual((code, out, err), (0, json.dumps({
                "state": "dispatched", "reason": None, "host_epoch": 1, "sequence": 2,
                "correlation_id": reserve["correlation_id"], "operation_id": f.INSTALL_OP
            }, sort_keys=True) + "\n", ""))
            self.assertFalse(result["sandbox_grant"]["independence_asserted"])


if __name__ == "__main__":
    unittest.main()
