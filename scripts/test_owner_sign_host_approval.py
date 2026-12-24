#!/usr/bin/env python3
"""The owner signer emits approvals both the Control projection and the Host accept."""
import copy
import datetime as dt
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in ("scripts", "infra/ops-control", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / folder))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import owner_sign_host_approval as signer  # noqa: E402
import release_host_pull as hp  # noqa: E402
import test_bakata_ops_host_pull as base  # noqa: E402
import test_bci_host_agent_ed25519 as fx  # noqa: E402

NOW = base.NOW


@unittest.skipIf(fx.Ed25519PrivateKey is None, "cryptography unavailable")
class OwnerSignHostApprovalTests(unittest.TestCase):
    def setUp(self):
        self.private = fx.owner_fixture_key()
        self.registry = fx.owner_fixture_registry()
        self.key_id = signer.resolve_key_id(self.private, self.registry)
        self.clock = NOW

    def sign(self, operation, approval, **kwargs):
        return signer.build_signed_approval(
            operation=operation, approval=approval, private=self.private,
            key_id=self.key_id, **kwargs)

    def prove(self, document, operation, install_pins=None, **kwargs):
        # The proof reads the pins that were signed, never the raw request.
        if install_pins is not None:
            document = copy.deepcopy(document)
            document["owner_act"]["payload"]["install"] = install_pins
        signer.prove(document, operation=operation,
                     registry_raw=self.registry, now=self.clock, **kwargs)

    def test_stage_approval_is_accepted_by_both_consumers(self):
        operation = base.core()
        document = self.sign(operation, base.approval(operation))
        self.prove(document, operation)
        self.assertEqual(document["owner_act"]["sequence"], operation["sequence"])
        self.assertEqual(document["owner_act"]["purpose"], "owner-authorization")

    def test_install_approval_binds_the_latch_pins(self):
        operation = base.core(kind=hp.RELEASE_INSTALL, operation_id=base.INSTALL_OP,
                              nonce=base.INSTALL_NONCE)
        approval = base.approval(operation)
        document = self.sign(operation, approval, install_pins=base.INSTALL_PINS)
        self.prove(document, operation, install_pins=base.INSTALL_PINS)
        self.assertEqual(document["owner_act"]["payload"]["install"],
                         hp.install_approval_pins(base.INSTALL_PINS))
        with self.assertRaises((hp.Rejected, ed.Invalid)):
            self.prove(document, operation,
                       install_pins=dict(hp.install_approval_pins(
                           base.INSTALL_PINS), latch_generation=4))

    def test_install_without_pins_and_stage_with_pins_are_refused(self):
        install = base.core(kind=hp.RELEASE_INSTALL, operation_id=base.INSTALL_OP,
                            nonce=base.INSTALL_NONCE)
        with self.assertRaises(signer.Refused):
            self.sign(install, base.approval(install))
        stage = base.core()
        with self.assertRaises(signer.Refused):
            self.sign(stage, base.approval(stage), install_pins=base.INSTALL_PINS)

    def test_observe_approval_is_accepted(self):
        operation = base.observe_operation()
        approval = self.observe_approval(operation)
        document = self.sign(operation, approval)
        self.prove(document, operation)

    def observe_approval(self, operation):
        row = {"schema": hp.APPROVAL_SCHEMA,
               "operation_id": operation["operation_id"],
               "type": operation["type"],
               "parameters_sha256": operation["parameters_sha256"],
               "host_id": operation["host_id"],
               "host_epoch": operation["host_epoch"],
               "sequence": operation["sequence"], "owner_sub": base.SUB,
               "not_before": operation["not_before"],
               "claim_before": operation["claim_before"],
               "approved_at": hp._time(NOW)}
        return hp.validate_approval(row, operation)

    def test_a_tampered_document_or_foreign_key_is_rejected(self):
        operation = base.core()
        document = self.sign(operation, base.approval(operation))
        tampered = copy.deepcopy(document)
        tampered["owner_act"]["signature_ed25519"] = fx.b64(b"\x00" * 64)
        with self.assertRaises(ed.Invalid):
            self.prove(tampered, operation)
        stranger = fx.Ed25519PrivateKey.generate()
        with self.assertRaises(signer.Refused):
            signer.resolve_key_id(stranger, self.registry)
        forged = signer.build_signed_approval(
            operation=operation, approval=base.approval(operation),
            private=stranger, key_id=self.key_id)
        with self.assertRaises(ed.Invalid):
            self.prove(forged, operation)

    def test_approval_for_another_operation_is_rejected(self):
        operation = base.core()
        other = base.core(operation_id="9" * 64, nonce="8" * 64)
        document = self.sign(operation, base.approval(operation))
        with self.assertRaises((hp.Rejected, envelope.Invalid)):
            self.prove(document, other)

    def request_file(self, directory, operation, approval, **extra):
        path = Path(directory) / "request.json"
        path.write_text(json.dumps(dict(operation=operation, approval=approval,
                                        **extra)), encoding="utf-8")
        return path

    def run_main(self, directory, *flags, answer="x", now=NOW, request=None):
        import contextlib
        import io
        operation = base.core()
        request = request or self.request_file(
            directory, operation, base.approval(operation))
        argv = ["--custody", directory, "--public", directory,
                "--registry", str(Path(directory) / "reg"),
                "--request", str(request),
                "--output", str(Path(directory) / "out.json")]
        argv += list(flags)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            code = signer.main(argv, now=now, ask=lambda _prompt: answer)
        return code, err.getvalue()

    def test_target_flag_must_match_the_environment(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            code, err = self.run_main(directory, "--target", "sandbox")
            self.assertEqual(code, 2)
            self.assertIn("target-flag-does-not-match-environment", err)

    def test_window_closed_or_unconfirmed_or_existing_output_refuses(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            late = base.END + dt.timedelta(minutes=1)
            code, err = self.run_main(directory, "--target", "prod", now=late)
            self.assertIn("operation-window-not-open-now", err)
            code, err = self.run_main(directory, "--target", "prod",
                                      answer="wrong")
            self.assertEqual((code, "not-confirmed" in err), (2, True))
            (Path(directory) / "out.json").write_text("x")
            code, err = self.run_main(directory, "--target", "prod")
            self.assertIn("output-exists", err)

    def test_trust_requires_its_anchor_and_bad_request_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            code, err = self.run_main(directory, "--target", "prod",
                                      "--trust", str(Path(directory) / "t"))
            self.assertIn("trust-and-anchor-go-together", err)
            bad = Path(directory) / "bad.json"
            bad.write_text(json.dumps({"operation": {}, "approval": {},
                                       "extra": 1}))
            code, err = self.run_main(directory, "--target", "prod",
                                      request=bad)
            self.assertIn("invalid-request", err)
            self.assertFalse((Path(directory) / "out.json").exists())

    def test_summary_names_target_destination_and_pins(self):
        operation = base.core(kind=hp.RELEASE_INSTALL, operation_id=base.INSTALL_OP,
                              nonce=base.INSTALL_NONCE)
        text = signer.summary(operation, base.approval(operation),
                              hp.install_approval_pins(base.INSTALL_PINS))
        for needle in ("PRODUCTION", hp.BUCKET, operation["operation_id"],
                       signer.destination_for(operation), "latch_generation"):
            self.assertIn(needle, text)

    def test_output_is_canonical_json(self):
        operation = base.core()
        document = self.sign(operation, base.approval(operation))
        self.assertEqual(json.loads(envelope.canonical(document)), document)

    def run_signing(self, directory, *entries, now=NOW, on_prompt=None):
        """Run main() against a really sealed custody file; count prompts."""
        import contextlib
        import io
        from unittest import mock
        from cryptography.hazmat.primitives import serialization
        ceremony = signer.key_ceremony
        directory = Path(directory)
        private_raw = self.private.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
            serialization.NoEncryption())
        public_raw = signer._public_raw(self.private)
        (directory / ceremony.CUSTODY_FILE).write_bytes(ceremony._seal(
            ceremony.OWNER, private_raw, public_raw, self.PASSPHRASE))
        (directory / "reg").write_bytes(self.registry)
        operation = base.core()
        request = self.request_file(directory, operation,
                                    base.approval(operation))
        argv = ["--custody", str(directory), "--public", str(directory),
                "--registry", str(directory / "reg"), "--target", "prod",
                "--request", str(request),
                "--output", str(directory / "out.json")]
        out, err = io.StringIO(), io.StringIO()
        pending = list(entries)

        def typed(_prompt):
            if on_prompt:
                on_prompt()
            return pending.pop(0)

        with mock.patch.object(ceremony, "load_published",
                               return_value={ceremony.OWNER: public_raw}), \
                mock.patch.object(signer.getpass, "getpass",
                                  side_effect=typed) as prompt, \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = signer.main(
                argv, now=now,
                ask=lambda _prompt: operation["operation_id"][:12])
        for entry in entries:
            self.assertNotIn(entry, out.getvalue() + err.getvalue())
        return code, err.getvalue(), prompt.call_count

    PASSPHRASE = "correct horse battery staple"
    FAILURE = ("refused: CeremonyError: RESTORE FAILED: "
               "wrong passphrase or corrupted custody file")

    def test_a_wrong_passphrase_can_be_re_entered(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            code, err, prompts = self.run_signing(
                directory, "mistyped passphrase", self.PASSPHRASE)
            self.assertEqual((code, prompts), (0, 2))
            self.assertIn("attempt 1/3", err)
            operation = base.core()
            document = self.sign(operation, base.approval(operation))
            self.assertEqual((Path(directory) / "out.json").read_bytes(),
                             envelope.canonical(document) + b"\n")

    def test_three_wrong_passphrases_fail_as_before(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            code, err, prompts = self.run_signing(
                directory, "mistyped one", "mistyped two", "mistyped three",
                self.PASSPHRASE)
            self.assertEqual((code, prompts), (2, 3))
            self.assertEqual(err.splitlines()[-1], self.FAILURE)
            self.assertFalse((Path(directory) / "out.json").exists())
            self.assertFalse((Path(directory) / "out.json.partial").exists())

    def test_other_custody_errors_do_not_retry(self):
        import tempfile
        from unittest import mock
        other = signer.key_ceremony.CeremonyError(
            "RESTORE FAILED: fingerprint mismatch for owner-authorization")
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(signer.key_ceremony, "open_custody",
                                   side_effect=other):
                code, err, prompts = self.run_signing(
                    directory, "first entry", self.PASSPHRASE)
            self.assertEqual((code, prompts), (2, 1))
            self.assertIn("fingerprint mismatch", err)
            self.assertFalse((Path(directory) / "out.json").exists())

    def run_on_real_clock(self, directory, start, signing):
        """No injected ``now``: time moves while the passphrase is typed."""
        from types import SimpleNamespace
        from unittest import mock
        current = [start]
        clock = SimpleNamespace(
            datetime=SimpleNamespace(now=lambda _zone: current[0]),
            timezone=dt.timezone)
        with mock.patch.object(signer, "dt", clock), \
                mock.patch.object(
                    signer, "build_signed_approval",
                    wraps=signer.build_signed_approval) as build:
            code, err, _ = self.run_signing(
                directory, self.PASSPHRASE, now=None,
                on_prompt=lambda: current.__setitem__(0, signing))
        return code, err, build.call_count

    def test_window_closing_at_the_prompts_refuses_without_signing(self):
        import tempfile
        for signing in (base.END, base.END + dt.timedelta(hours=5)):
            with self.subTest(signing=signing), \
                    tempfile.TemporaryDirectory() as directory:
                code, err, signed = self.run_on_real_clock(
                    directory, NOW, signing)
                self.assertEqual(code, 2)
                self.assertIn("operation-window-not-open-now", err)
                self.assertEqual(signed, 0)
                self.assertFalse((Path(directory) / "out.json").exists())
                self.assertFalse(
                    (Path(directory) / "out.json.partial").exists())

    def test_window_still_open_at_signing_signs_as_before(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            code, _, signed = self.run_on_real_clock(
                directory, NOW, base.END - dt.timedelta(seconds=1))
            self.assertEqual((code, signed), (0, 1))
            operation = base.core()
            document = self.sign(operation, base.approval(operation))
            self.assertEqual((Path(directory) / "out.json").read_bytes(),
                             envelope.canonical(document) + b"\n")

    def test_injected_now_never_reads_the_real_clock(self):
        import tempfile
        from types import SimpleNamespace
        from unittest import mock
        clock = SimpleNamespace(datetime=SimpleNamespace(
            now=mock.Mock(side_effect=AssertionError("real clock read"))),
            timezone=dt.timezone)
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(signer, "dt", clock):
            code, _, _ = self.run_signing(directory, self.PASSPHRASE)
            self.assertEqual(code, 0)
            self.assertTrue((Path(directory) / "out.json").exists())


if __name__ == "__main__":
    unittest.main()
