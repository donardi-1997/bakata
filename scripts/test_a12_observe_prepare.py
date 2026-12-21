#!/usr/bin/env python3
"""The A12 observe preparation chain: request -> signer -> bundle."""
import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for folder in ("scripts", "infra/ops-control", "infra/host-agent"):
    sys.path.insert(0, str(ROOT / folder))

import a12_observe_prepare as prep  # noqa: E402
import owner_sign_host_approval as signer  # noqa: E402
import release_host_pull as hp  # noqa: E402
import test_bci_host_agent_ed25519 as fx  # noqa: E402

START = dt.datetime(2026, 12, 19, 21, 0, tzinfo=dt.timezone.utc)


@unittest.skipIf(fx.Ed25519PrivateKey is None, "cryptography unavailable")
class ObservePrepareTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(prep, "require_sandbox")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.registry = fx.owner_fixture_registry()
        self.sub = prep.derive_owner_sub(self.registry)

    def request(self, **overrides):
        kwargs = dict(profile="host-health", operation_id="a" * 64,
                      nonce="b" * 64, host_epoch=1, sequence=2,
                      not_before=START, owner_sub=self.sub)
        kwargs.update(overrides)
        return prep.build_request(**kwargs)

    def test_chain_produces_a_bundle_the_control_projection_accepts(self):
        request = self.request()
        operation, approval = request["operation"], request["approval"]
        key_id = signer.resolve_key_id(fx.owner_fixture_key(), self.registry)
        signed = signer.build_signed_approval(
            operation=operation, approval=approval,
            private=fx.owner_fixture_key(), key_id=key_id)
        signer.prove(signed, operation=operation, registry_raw=self.registry,
                     now=START + dt.timedelta(minutes=5))
        bundle = prep.build_bundle(signed, operation)
        self.assertEqual(set(bundle), {
            "signed_approval", "operation_id", "nonce", "host_epoch",
            "sequence", "not_before", "claim_before"})

    def test_window_is_within_the_host_maximum_and_starts_at_approval(self):
        request = self.request()
        start = dt.datetime.fromisoformat(request["operation"]["not_before"])
        end = dt.datetime.fromisoformat(request["operation"]["claim_before"])
        self.assertLessEqual(end - start, hp.MAX_WINDOW)
        self.assertEqual(request["approval"]["approved_at"],
                         request["operation"]["not_before"])

    def test_bundle_for_another_operation_is_refused(self):
        first, other = self.request(), self.request(
            operation_id="c" * 64, nonce="d" * 64)
        key_id = signer.resolve_key_id(fx.owner_fixture_key(), self.registry)
        signed = signer.build_signed_approval(
            operation=first["operation"], approval=first["approval"],
            private=fx.owner_fixture_key(), key_id=key_id)
        with self.assertRaises(hp.Rejected):
            prep.build_bundle(signed, other["operation"])

    def test_owner_sub_is_stable_and_non_secret(self):
        self.assertEqual(self.sub, prep.derive_owner_sub(self.registry))
        self.assertRegex(self.sub, r"^[0-9a-f-]{36}$")

    def test_production_target_is_refused(self):
        mock.patch.stopall()
        if hp.TARGET.sandbox:
            self.skipTest("environment selects the sandbox")
        with self.assertRaises(prep.Refused):
            prep.require_sandbox()
        self.assertEqual(prep.main(["idle", "--sequence", "1",
                                    "--confirm", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
