"""Exercise the offline CLI and real bundle loader without keys or cloud access."""
import base64
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra/host-agent"))

import owner_sign_host_approval as signer
import bakata_ops_pull_entry as entry
import host_agent_owner_approval as owner_approval
import test_bakata_ops_host_pull as fixtures

hp = entry.hp
TARGET = {
    "schema": hp.TARGET_SCHEMA, "account": "123456789012",
    "bucket": "bakata-sbx-test-bucket", "host_id": "bakata-sbx-test-host",
    "role_suffix": "SbxTest", "slot_writer_role_name": "bakata-sbx-test-slot",
    "approval_publisher_role_name": "bakata-sbx-test-approval",
}
CASE = {"correlation_id": "7" * 64, "claim_version_id": "case-version",
        "claim_sha256": "8" * 64}
ROLLBACK = {"predecessor_correlation_id": "9" * 64,
            "intake_version_id": "intake-version"}


class PrepareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "bundle.json"
        self.write("target", TARGET)
        target = hp.parse_sandbox_target(json.dumps(TARGET).encode())
        self.start(mock.patch.dict(os.environ, {hp.TARGET_ENV: str(self.path("target"))}))
        self.start(mock.patch.multiple(hp, TARGET=target, HOST_ID=target.host_id,
                                       BUCKET=target.bucket))
        self.plan = fixtures.plan()
        self.staging = fixtures.STAGING.copy()
        self.pins = deepcopy(fixtures.INSTALL_PINS)
        self.latch = deepcopy(fixtures.LATCH)
        self.op = fixtures.core(self.plan, kind=hp.RELEASE_INSTALL)
        self.act = fixtures.owner_act(self.plan, self.op)
        self.approval = hp.build_approval(self.op, self.act)
        self.signed = {
            "schema": hp.SIGNED_APPROVAL_SCHEMA, "approval": self.approval,
            "owner_act": {
                "schema": signer.ed.ACT_SCHEMA, "purpose": signer.CUSTODY_PURPOSE,
                "key_id": "owner-authorization-1-0123456789ab",
                "alg": "ed25519", "sequence": self.op["sequence"],
                "signed_at": int(fixtures.NOW.timestamp()),
                "signature_ed25519": "A" * 86,
                "payload": owner_approval.payload_for(
                    self.approval, self.op, signer.destination_for(self.op),
                    install_pins=self.pins),
            },
        }
        self.registry = b'{"fixture":"public registry test double"}'
        self.path("registry").write_bytes(self.registry)
        for name, row in {
            "plan": self.plan, "staging": self.staging, "owner-act": self.act,
            "request": {"operation": self.op, "approval": self.approval,
                        "install_pins": self.pins},
            "latch": self.latch, "signed": self.signed, "grant": {"case_pin": CASE},
        }.items():
            self.write(name, row)
        self.verify = self.start(mock.patch.object(
            signer.ed, "verify_act", side_effect=self.check_fixture_signature))

    def start(self, patch):
        obj = patch.start()
        self.addCleanup(patch.stop)
        return obj

    def check_fixture_signature(self, raw, registry, **kwargs):
        self.assertEqual(registry, self.registry)
        self.assertEqual(kwargs["now"], int(fixtures.NOW.timestamp()))
        if json.loads(raw)["signature_ed25519"] != "A" * 86:
            raise signer.ed.Invalid("invalid-signature")

    def path(self, name):
        return self.root / (name + ".json")

    def write(self, name, row):
        self.path(name).write_text(json.dumps(row), encoding="utf-8")

    def run_cli(self, *, omit=(), resume=False):
        import a12_install_prepare

        argv = []
        for name in ("plan", "request", "signed", "registry", "owner-act",
                     "staging", "latch", "grant"):
            if name not in omit:
                argv += ["--" + name, str(self.path(name))]
        argv += ["--output", str(self.output)]
        if resume:
            argv += ["--resume"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = a12_install_prepare.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def snapshot(self):
        return {path.name: path.read_bytes() for path in self.root.iterdir()}

    def refused(self, reason, **kwargs):
        before = self.snapshot()
        self.assertEqual(self.run_cli(**kwargs), (2, "", f"refused: {reason}\n"))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.output.exists())

    def check_bundle(self, grant, **kwargs):
        expected = {
            "owner_act": self.act, "signed_approval": self.signed, "staging": self.staging,
            "install_pins": self.pins, "latch": self.latch, **grant,
            **{name: self.op[name] for name in ("operation_id", "nonce", "host_epoch",
                                               "sequence", "not_before", "claim_before")},
        }
        text = json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n"
        raw = text.encode("ascii")
        encoded = base64.b64encode(raw).decode("ascii")
        before = self.snapshot()
        self.assertEqual(self.run_cli(**kwargs), (0, text + encoded + "\n", ""))
        self.assertEqual(self.snapshot(), {**before, self.output.name: raw})
        self.assertEqual(entry.load_install_bundle(self.output), expected)
        return raw

    def test_deterministic_case_bundle_round_trips_through_loader(self):
        self.assertEqual(self.check_bundle({"case_pin": CASE}).count(b"\n"), 1)
        self.output = self.path("second-output")
        self.check_bundle({"case_pin": CASE})
        self.assertEqual(self.output.read_bytes(), self.path("bundle").read_bytes())
        self.assertEqual(self.verify.call_count, 2)

    def test_rollback_bundle_round_trips_through_loader(self):
        self.write("grant", {"rollback": ROLLBACK})
        self.check_bundle({"rollback": ROLLBACK})
        self.verify.assert_called_once()

    def test_sandbox_first_install_bundle_round_trips_without_signing(self):
        from release_sandbox_grant import build_payload
        from release_dual_approval import APPROVAL_FIELDS

        self.pins["latch_generation"] = self.latch["row"]["generation"] = 1
        self.latch["row"].update(run_id=31, run_attempt=1)
        self.signed["owner_act"]["payload"] = owner_approval.payload_for(
            self.approval, self.op, signer.destination_for(self.op), install_pins=self.pins)
        self.write("request", {"operation": self.op, "approval": self.approval,
                               "install_pins": self.pins})
        self.write("latch", self.latch)
        self.write("signed", self.signed)
        payload = build_payload(target=hp.TARGET, operation=self.op, latch=self.latch,
                                intake_version_id="intake-v1")
        # This preparer checks the bundle shape and binding; only dispatch
        # verifies the two supplied grant signatures and signed anchor.
        grant = {"sandbox_grant": {"payload": payload, "owner": dict.fromkeys(APPROVAL_FIELDS),
                                   "verifier": dict.fromkeys(APPROVAL_FIELDS)}}
        self.write("grant", grant)
        self.check_bundle(grant)
        self.assertTrue(entry.install_bundle_shape(entry.load_install_bundle(self.output)))
        self.output = self.path("resume-output")
        self.refused("install-latch-not-admissible", resume=True)
        self.latch["row"]["phase"] = "send-intent"
        self.latch["version_id"] = "current-send-intent"
        self.write("latch", self.latch)
        self.refused("install-latch-not-admissible")
        self.check_bundle(grant, resume=True)
        self.output = self.path("wrong-target")
        payload["bucket"] = hp.PROD_BUCKET
        self.write("grant", grant)
        self.refused("sandbox-grant-binding-mismatch", resume=True)

    def test_production_selected_is_refused(self):
        os.environ.pop(hp.TARGET_ENV)
        self.refused("sandbox-target-required")
        self.verify.assert_not_called()

    def test_plan_does_not_match_operation_pins(self):
        self.write("plan", fixtures.plan(artifact_id=12))
        self.refused("plan-pin-mismatch")

    def test_install_pins_do_not_match_latch(self):
        latch = deepcopy(fixtures.LATCH)
        latch["row"]["generation"] += 1
        self.write("latch", latch)
        self.refused("install-latch-pin-mismatch")

    def test_missing_signed_approval(self):
        self.refused("signed-approval-required", omit=("signed",))

    def test_invalid_signature_is_refused(self):
        self.signed["owner_act"]["signature_ed25519"] = "B" + "A" * 85
        self.write("signed", self.signed)
        self.refused("invalid-signature")
        self.verify.assert_called_once()

    def test_missing_grant_never_writes_to_s3_or_signs(self):
        store = fixtures.FakeS3()
        forbidden = AssertionError("must stay offline and must not sign")
        with (mock.patch.object(entry, "boto3_session_factory", side_effect=forbidden) as aws,
              mock.patch.object(store, "put_object", side_effect=forbidden) as put,
              mock.patch.object(entry, "build_workers", return_value=store) as workers,
              mock.patch.object(hp.OwnerApprovalPublisher, "publish",
                                side_effect=forbidden) as publish,
              mock.patch.object(signer, "build_signed_approval",
                                side_effect=forbidden) as sign,
              mock.patch.object(signer.key_ceremony, "open_custody",
                                side_effect=forbidden) as custody):
            self.refused("grant-required", omit=("grant",))
        for check in (aws, put, workers, publish, sign, custody, self.verify):
            check.assert_not_called()
        self.assertEqual((store.puts, store.version), ([], 0))

    def test_grant_must_choose_exactly_one_path(self):
        for grant in ({"case_pin": CASE, "rollback": ROLLBACK}, {}):
            with self.subTest(grant=grant):
                self.write("grant", grant)
                self.refused("invalid-bundle")

    def test_rollback_without_a_grant_is_refused(self):
        for grant in (None, {}, dict(ROLLBACK, intake_version_id="")):
            with self.subTest(grant=grant):
                self.write("grant", {"rollback": grant})
                self.refused("rollback-grant-required")


if __name__ == "__main__":
    unittest.main()
