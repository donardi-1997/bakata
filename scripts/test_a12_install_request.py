"""Exercise the offline install-request CLI without keys, signing or cloud access."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import datetime as dt
import io
import json
import os
from pathlib import Path
import socket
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
INPUTS = ("plan", "staging", "latch", "identity", "install-pins", "owner-act")


class RequestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "request.json"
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
        self.identity = {
            "operation_id": fixtures.OP, "nonce": fixtures.NONCE, "host_epoch": 1,
            "sequence": 1, "not_before": fixtures.START.isoformat(),
            "owner_sub": fixtures.SUB,
            "authorization": fixtures.center.PROD_AUTHORIZATION,
        }
        for name, row in {
            "plan": self.plan, "staging": self.staging, "latch": self.latch,
            "identity": self.identity, "install-pins": self.pins, "owner-act": self.act,
        }.items():
            self.write(name, row)

    def start(self, patch):
        obj = patch.start()
        self.addCleanup(patch.stop)
        return obj

    def path(self, name):
        return self.root / (name + ".json")

    def write(self, name, row):
        self.path(name).write_text(json.dumps(row), encoding="utf-8")

    def run_cli(self, *, omit=(), extra=(), now=fixtures.NOW):
        import a12_install_request

        argv = []
        for name in INPUTS:
            if name not in omit:
                argv += ["--" + name, str(self.path(name))]
        argv += ["--output", str(self.output), *extra]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = a12_install_request.main(argv, now=now)
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def snapshot(self):
        return {path.name: path.read_bytes() for path in self.root.iterdir()}

    def refused(self, reason, **kwargs):
        before = self.snapshot()
        self.assertEqual(self.run_cli(**kwargs), (2, "", f"refused: {reason}\n"))
        self.assertEqual(self.snapshot(), before)

    def refused_row(self, name, row, reason):
        original = self.path(name).read_bytes()
        self.write(name, row)
        self.refused(reason)
        self.path(name).write_bytes(original)

    def generate(self, **kwargs):
        before = self.snapshot()
        self.assertEqual(self.run_cli(**kwargs), (0, "", ""))
        raw = self.output.read_bytes()
        self.assertEqual(self.snapshot(), {**before, self.output.name: raw})
        return raw

    def test_request_round_trips_through_install_preparer(self):
        import a12_install_prepare

        raw = self.generate()
        request = json.loads(raw)
        approval = hp.build_approval(self.op, self.act)
        self.assertEqual(request, {"operation": self.op, "approval": approval,
                                   "install_pins": self.pins})
        self.assertIsNone(request["operation"]["approval"])
        self.assertEqual(hp.validate_approval(request["approval"], request["operation"]),
                         approval)

        # A test double stands in for the separate owner signer.
        signed = {
            "schema": hp.SIGNED_APPROVAL_SCHEMA, "approval": approval,
            "owner_act": {
                "schema": signer.ed.ACT_SCHEMA, "purpose": signer.CUSTODY_PURPOSE,
                "key_id": "owner-authorization-1-0123456789ab", "alg": "ed25519",
                "sequence": self.op["sequence"],
                "signed_at": int(fixtures.NOW.timestamp()),
                "signature_ed25519": "A" * 86,
                "payload": owner_approval.payload_for(
                    approval, self.op, signer.destination_for(self.op),
                    install_pins=self.pins),
            },
        }
        self.write("signed", signed)
        self.write("grant", {"case_pin": {
            "correlation_id": "7" * 64, "claim_version_id": "case-version",
            "claim_sha256": "8" * 64}})
        self.path("registry").write_bytes(b"{}")
        bundle = self.root / "bundle.json"
        argv = []
        for name, path in (("plan", "plan"), ("request", "request"), ("signed", "signed"),
                           ("registry", "registry"), ("owner-act", "owner-act"),
                           ("staging", "staging"), ("latch", "latch"), ("grant", "grant")):
            argv += ["--" + name, str(self.path(path))]
        stderr = io.StringIO()
        with mock.patch.object(signer.ed, "verify_act"), \
                redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = a12_install_prepare.main(argv + ["--output", str(bundle)])
        self.assertEqual((code, stderr.getvalue()), (0, ""))
        self.assertEqual(entry.load_install_bundle(bundle)["install_pins"], self.pins)

    def test_same_inputs_give_identical_bytes_at_any_open_time(self):
        first = self.generate()
        self.assertEqual(first.count(b"\n"), 1)
        self.output = self.path("second")
        early = fixtures.START - dt.timedelta(hours=1)
        self.assertEqual(self.generate(now=early), first)

    def test_non_sandbox_target_is_refused(self):
        os.environ.pop(hp.TARGET_ENV)
        self.refused("sandbox-target-required")

    def test_each_missing_input_is_refused(self):
        for name in INPUTS:
            with self.subTest(name=name):
                before = self.snapshot()
                code, stdout, stderr = self.run_cli(omit=(name,))
                self.assertEqual((code, stdout), (2, ""))
                self.assertIn("one of the arguments --owner-act --emit-owner-act is required"
                              if name == "owner-act" else "required: --" + name, stderr)
                self.assertEqual(self.snapshot(), before)

    def test_extra_inputs_are_refused(self):
        code, stdout, stderr = self.run_cli(extra=("--resume",))
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("unrecognized arguments: --resume", stderr)
        self.assertFalse(self.output.exists())
        for name, row, reason in (
            ("identity", dict(self.identity, claim_before=self.op["claim_before"]),
             "invalid-operation-identity"),
            ("staging", dict(self.staging, extra=1), "invalid-staging-pins"),
            ("latch", dict(self.latch, extra=1), "install-latch-required"),
            ("install-pins", dict(self.pins, extra=1), "invalid-install-approval-pins"),
            ("owner-act", dict(self.act, extra=1), "invalid-owner-act"),
        ):
            with self.subTest(name=name):
                self.refused_row(name, row, reason)

    def test_missing_identity_field_is_refused(self):
        row = dict(self.identity)
        del row["nonce"]
        self.refused_row("identity", row, "invalid-operation-identity")

    def test_identity_must_match_owner_act(self):
        for field, value, reason in (
            ("operation_id", "1" * 64, "owner-act-operation-mismatch"),
            ("sequence", 2, "owner-act-operation-mismatch"),
            ("host_epoch", 2, "owner-act-operation-mismatch"),
            ("not_before", fixtures.NOW.isoformat(), "owner-act-operation-mismatch"),
            ("nonce", "bad", "invalid-nonce"),
            ("owner_sub", fixtures.OTHER_SUB, "owner-mismatch"),
            ("authorization", "something-else", "authorization-mismatch"),
        ):
            with self.subTest(field=field):
                self.refused_row("identity", dict(self.identity, **{field: value}), reason)

    def test_plan_and_pin_mismatches_are_refused(self):
        self.refused_row("plan", fixtures.plan(artifact_id=12), "owner-act-plan-mismatch")
        self.refused_row("plan", fixtures.plan(publisher_run=8), "owner-act-plan-mismatch")
        self.refused_row("install-pins", dict(self.pins, latch_nonce="7" * 64),
                         "install-latch-pin-mismatch")

    def test_latch_for_another_correlation_or_phase_is_refused(self):
        for field, value, reason in (
            ("correlation_id", "7" * 64, "install-latch-correlation-mismatch"),
            ("phase", "send-intent", "install-latch-not-admissible"),
            ("command_id", fixtures.COMMAND, "install-latch-not-admissible"),
        ):
            latch = deepcopy(self.latch)
            latch["row"][field] = value
            with self.subTest(field=field):
                self.refused_row("latch", latch, reason)

    def test_expired_window_is_refused(self):
        for now in (fixtures.END, fixtures.END + dt.timedelta(days=1)):
            with self.subTest(now=now):
                self.refused("operation-window-not-open-now", now=now)

    def test_existing_output_is_never_replaced(self):
        self.output.write_bytes(b"keep")
        self.refused("output-exists")

    def emit(self, **kwargs):
        return self.run_cli(omit=("owner-act",), extra=("--emit-owner-act",), **kwargs)

    def emit_refused(self, reason):
        before = self.snapshot()
        self.assertEqual(self.emit(), (2, "", f"refused: {reason}\n"))
        self.assertEqual(self.snapshot(), before)

    def test_emitted_owner_act_round_trips_into_the_same_request(self):
        import a12_observe_prepare

        operation = fixtures.core(
            self.plan, kind=hp.RELEASE_INSTALL,
            claim_before=fixtures.START + a12_observe_prepare.WINDOW)
        act = hp.build_owner_act(
            self.plan, operation, owner_sub=fixtures.SUB, approved_at=fixtures.START,
            authorization=fixtures.center.PROD_AUTHORIZATION)
        self.path("owner-act").unlink()
        self.output = self.path("owner-act")
        before = self.snapshot()
        self.assertEqual(self.emit(), (0, "", ""))
        raw = self.output.read_bytes()
        self.assertEqual(self.snapshot(), {**before, self.output.name: raw})
        self.assertEqual(json.loads(raw), act)

        self.output = self.path("request")
        self.assertEqual(json.loads(self.generate()), {
            "operation": operation, "approval": hp.build_approval(operation, act),
            "install_pins": self.pins})

    def test_both_modes_build_the_identical_operation(self):
        real, built = hp.build_operation, []

        def record(*args, **kwargs):
            built.append(real(*args, **kwargs))
            return built[-1]

        self.output = self.path("emitted")
        with mock.patch.object(hp, "build_operation", side_effect=record):
            self.assertEqual(self.emit(), (0, "", ""))
            self.path("owner-act").write_bytes(self.output.read_bytes())
            self.output = self.path("request")
            self.generate()
        self.assertEqual(len(built), 2)
        self.assertEqual(built[0], built[1])

    def test_owner_act_is_deterministic_and_create_only(self):
        self.output = self.path("first")
        self.assertEqual(self.emit(), (0, "", ""))
        first = self.output.read_bytes()
        self.output = self.path("second")
        self.assertEqual(self.emit(now=fixtures.START - dt.timedelta(hours=1)), (0, "", ""))
        self.assertEqual(self.output.read_bytes(), first)
        self.output.write_bytes(b"keep")
        self.emit_refused("output-exists")

    def test_owner_act_refusals(self):
        for name, row, reason in (
            ("plan", fixtures.plan(artifact_id=12), "install-latch-correlation-mismatch"),
            ("install-pins", dict(self.pins, latch_nonce="7" * 64),
             "install-latch-pin-mismatch"),
            ("identity", dict(self.identity, operation_id="bad"), "invalid-operation-id"),
            ("identity", dict(self.identity, owner_sub="bad"), "invalid-owner"),
            ("identity", dict(self.identity, authorization="other"),
             "authorization-required"),
            ("identity", dict(self.identity, approved_at=self.identity["not_before"]),
             "invalid-operation-identity"),
            ("identity", dict(self.identity, not_before="soon"), "invalid-time"),
        ):
            original = self.path(name).read_bytes()
            self.write(name, row)
            with self.subTest(reason=reason):
                self.emit_refused(reason)
            self.path(name).write_bytes(original)
        os.environ.pop(hp.TARGET_ENV)
        self.emit_refused("sandbox-target-required")

    def test_owner_act_for_an_expired_window_is_refused(self):
        before = self.snapshot()
        self.assertEqual(self.emit(now=fixtures.START + dt.timedelta(minutes=15)),
                         (2, "", "refused: operation-window-not-open-now\n"))
        self.assertEqual(self.snapshot(), before)

    def test_owner_act_and_emit_mode_are_mutually_exclusive(self):
        code, stdout, stderr = self.run_cli(extra=("--emit-owner-act",))
        self.assertEqual((code, stdout), (2, ""))
        self.assertIn("not allowed with argument", stderr)
        self.assertFalse(self.output.exists())

    def test_never_signs_or_touches_the_network(self):
        forbidden = AssertionError("must stay offline and must not sign")
        checks = [self.start(mock.patch.object(obj, name, side_effect=forbidden))
                  for obj, name in (
                      (socket.socket, "connect"), (socket, "create_connection"),
                      (entry, "boto3_session_factory"), (entry, "build_workers"),
                      (hp.OwnerApprovalPublisher, "publish"),
                      (signer, "build_signed_approval"), (signer, "unlock_custody"),
                      (signer.key_ceremony, "open_custody"))]
        self.assertNotIn(b"signature", self.generate())
        self.output = self.path("emitted")
        self.assertEqual(self.emit(), (0, "", ""))
        self.assertNotIn(b"signature", self.output.read_bytes())
        for check in checks:
            check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
