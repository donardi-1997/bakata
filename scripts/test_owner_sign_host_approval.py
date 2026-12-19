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

    def prove(self, document, operation, **kwargs):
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
        with self.assertRaises(hp.Rejected):
            self.prove(document, operation,
                       install_pins=dict(base.INSTALL_PINS, latch_generation=4))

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

    def test_output_is_canonical_json(self):
        operation = base.core()
        document = self.sign(operation, base.approval(operation))
        self.assertEqual(json.loads(envelope.canonical(document)), document)


if __name__ == "__main__":
    unittest.main()
