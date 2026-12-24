#!/usr/bin/env python3
"""Offline A12-8 segment: observe(n) -> stage(n+1) -> observe(n+2).

Control dispatch, the real Host Agent runtime and the real StageExecutor run
over one versioned in-memory S3. The staged composite comes from the existing
``channel.stage_world`` fixture; ``a12_stage_prepare.py`` is exercised only by
the determinism test. No AWS, SSH, SSM or network.

Run::

    python scripts/test_a12_stage_segment.py -v
"""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
for _relative in ("scripts", "infra/host-agent", "infra/ops-control"):
    _path = str(ROOT / _relative)
    if _path not in sys.path:
        sys.path.insert(0, _path)

# The segment runs against the default (production-shaped) target, exactly like
# the integral E2E; the sandbox selector must not leak in from the environment.
os.environ.pop("BAKATA_HOST_AGENT_SANDBOX_TARGET", None)

import a12_stage_prepare  # noqa: E402
import bakata_candidate_runtime_layer as layer  # noqa: E402
import bpr_provenance as bpr  # noqa: E402
import host_agent_claim as claim_module  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import owner_sign_host_approval as signer  # noqa: E402
import release_host_pull as hp  # noqa: E402
import test_a12_stage_prepare as prep  # noqa: E402
import test_bakata_ops_host_pull as pull_fixtures  # noqa: E402
import test_bci_host_agent as host_fixtures  # noqa: E402
import test_bci_host_agent_ed25519 as ed_fixtures  # noqa: E402
import test_bci_host_pull_e2e_integral as channel  # noqa: E402
import test_bpr_provenance as provenance_tests  # noqa: E402

# test_a12_stage_prepare binds these in its setUpModule, which also selects a
# sandbox target. Bind them here instead so its fixture builder is reused as is.
prep.hp, prep.bpr, prep.provenance_tests = hp, bpr, provenance_tests
prep.stage_tests, prep.layer, prep.channel, prep.signer = (
    host_fixtures, layer, channel, signer)

HOST = host_fixtures.HOST
OBSERVE_1, OBSERVE_3 = "1" * 64, "3" * 64
NONCE_1, NONCE_3 = "4" * 64, "5" * 64


class NoNetwork(AssertionError):
    pass


def _refuse(*_args, **_kwargs):
    raise NoNetwork("network or process use is forbidden offline")


class StageSegmentTests(prep.StagePrepareTests):
    """Inherits only the reviewed BPR fixture builder (see load_tests)."""

    def setUp(self):
        super().setUp()
        self.s3 = channel.VersionedS3()
        self.agent_root = self.root / "agent"

    @staticmethod
    def snapshot(path):
        """Byte-exact identity of a link or file; None when absent."""
        if path.is_symlink():
            return ("link", os.readlink(path))
        if path.is_file():
            return ("file", path.read_bytes())
        return None

    def seed_current(self, harness):
        """Predecessor `current` pointing at the live previous release."""
        try:
            harness.current.symlink_to(harness.previous,
                                       target_is_directory=True)
        except (OSError, NotImplementedError):
            # Windows without symlink rights: a marker file is still compared
            # byte for byte (the executor's read_current is injected).
            harness.current.write_bytes(str(harness.previous).encode())
        seeded = self.snapshot(harness.current)
        self.assertIsNotNone(seeded)
        return seeded

    def writes(self, key):
        return len([put for put in self.s3.puts if put["Key"] == key])

    def dispatch_observe(self, sequence, operation_id, nonce):
        core = hp.build_observe_operation(
            "host-health", operation_id=operation_id, nonce=nonce,
            host_epoch=1, sequence=sequence, not_before=channel.START,
            claim_before=channel.END)
        signed = ed_fixtures.signed_approval(
            core, pull_fixtures.observe_approval(
                core, owner=channel.OWNER, approved_at=channel.NOW))
        outcome = hp.dispatch_host_observe(
            profile="host-health",
            slot=hp.SlotProjection(self.s3, role=hp.SLOT_WRITER_ROLE),
            approval=hp.OwnerApprovalPublisher(
                self.s3, role=hp.APPROVAL_WRITER_ROLE),
            now=channel.NOW, operation_id=operation_id, nonce=nonce,
            host_epoch=1, sequence=sequence, not_before=channel.START,
            claim_before=channel.END, signed_approval=signed,
            dispatch_input=True, bco_dispatch_enabled="true")
        self.assertEqual(outcome["state"], "dispatched", outcome)
        self.assertFalse(outcome["ssm_invoked"])

    def test_observe_stage_observe_segment(self):
        with mock.patch("socket.socket.connect", _refuse), \
                mock.patch("socket.create_connection", _refuse), \
                mock.patch("socket.getaddrinfo", _refuse), \
                mock.patch.object(subprocess, "Popen", _refuse):
            self.run_segment()

    def run_segment(self):
        harness = channel.stage_world(self)
        current_before = self.seed_current(harness)
        params = harness.params
        plan = channel.deploy_plan(params)
        staging = channel.staging_from(params)
        stage_id = params["operation_id"]
        steps = [(1, OBSERVE_1), (2, stage_id), (3, OBSERVE_3)]
        agent, local, _clock, observed = host_fixtures.make_agent(
            self.s3, self.agent_root, clock=harness.clock,
            stage_executor=harness.executor())
        slot_key = slot.slot_key(HOST)
        deliveries = []

        for sequence, operation_id in steps:
            slots_before = self.writes(slot_key)
            if sequence == 2:
                outcome, *_ = channel.dispatch(self, plan, staging,
                                               sequence=sequence)
                self.assertEqual(outcome["state"], "dispatched", outcome)
            else:
                self.dispatch_observe(
                    sequence, operation_id,
                    NONCE_1 if sequence == 1 else NONCE_3)
            # Exactly one slot advance, one approval for this delivery.
            self.assertEqual(self.writes(slot_key), slots_before + 1)
            self.assertEqual(self.writes(slot.approval_key(HOST, operation_id)), 1)
            delivery = slot.SlotReader(self.s3, HOST).read()
            self.assertEqual(delivery.operation["sequence"], sequence)
            self.assertEqual(delivery.operation["operation_id"], operation_id)
            deliveries.append(delivery)

            result = agent.process(delivery)
            self.assertEqual(result["state"], "succeeded", result)
            self.assertEqual(self.writes(slot.claim_key(HOST, operation_id)), 1)
            self.assertEqual(self.writes(slot.receipt_key(HOST, operation_id)), 1)
            self.assertEqual(local.high_water(), (1, sequence))
            stored = receipt.ReceiptStore(self.s3, HOST).read(operation_id)
            self.assertEqual(stored["row"]["state"], "succeeded")
            self.assertFalse(stored["row"]["deployment_verified"])
            kind = claim_module.ClaimStore(self.s3, HOST).read(operation_id)
            self.assertEqual(kind["row"]["type"],
                             "release.stage" if sequence == 2 else "observe")

        # Totals: one slot write per delivery, 1/1/1 per operation, observes ran.
        self.assertEqual(self.writes(slot_key), 3)
        self.assertEqual([op["parameters"] for op in observed],
                         [{"profile": "host-health"}] * 2)
        self.assertEqual(
            [self.writes(slot.claim_key(HOST, i)) for _s, i in steps], [1, 1, 1])
        self.assertEqual(
            [self.writes(slot.receipt_key(HOST, i)) for _s, i in steps], [1, 1, 1])

        # No rearm and no second execution of any consumed signal.
        puts_before = len(self.s3.puts)
        for delivery in deliveries:
            replay = agent.process(delivery)
            # Older slots are superseded; the live one already has its receipt.
            self.assertIn((replay["state"], replay["reason"]),
                          {("replaced", "stale-slot"), ("done", "receipt-exists")})
            self.assertEqual(len(self.s3.puts), puts_before)
        self.assertEqual(len(self.s3.puts), puts_before)
        self.assertEqual(self.writes(slot_key), 3)
        self.assertEqual(len(observed), 2)
        self.assertEqual(local.high_water(), (1, 3))
        self.assertEqual(len([p for p in harness.releases.iterdir()
                              if p.name.startswith(params["sha"] + "-")]), 1)

        # Stage leaves `current`, the switch journal and every latch untouched.
        self.assertEqual(self.snapshot(harness.current), current_before)
        self.assertEqual(self.snapshot(harness.previous / "runtime-manifest.json"),
                         ("file", harness.previous_manifest))
        self.assertFalse(harness.journal.exists())
        self.assertFalse(harness.activation.exists())
        self.assertEqual([key for key in self.s3.objects if "latch" in key.lower()], [])
        cid = params["correlation_id"]
        self.assertEqual([key for key in self.s3.objects if cid in key], [])
        names = [path.name for path in self.agent_root.rglob("*")]
        self.assertFalse([name for name in names if cid in name], names)

        # The stage artifact is read by the exact pinned VersionId.
        key = slot.artifact_key(HOST, params["composite_digest"])
        reads = [get for get in self.s3.gets if get["Key"] == key]
        self.assertTrue(reads)
        self.assertEqual({get.get("VersionId") for get in reads},
                         {params["composite_version"]})
        self.assertEqual(self.writes(key), 1)
        stored_raw = self.s3.raw(key, params["composite_version"])
        self.assertEqual(hashlib.sha256(stored_raw).hexdigest(),
                         params["composite_digest"])
        self.assertEqual(len(stored_raw), params["composite_bytes"])

    def test_concurrent_claim_admits_one_writer_and_one_receipt(self):
        with mock.patch("socket.socket.connect", _refuse), \
                mock.patch.object(subprocess, "Popen", _refuse):
            self.dispatch_observe(1, OBSERVE_1, NONCE_1)
            delivery = slot.SlotReader(self.s3, HOST).read()
            clock = host_fixtures.FakeClock(channel.NOW)
            rival, _local, _clock, rival_calls = host_fixtures.make_agent(
                self.s3, self.root / "rival", clock=clock)
            agent, _local, _clock, calls = host_fixtures.make_agent(
                self.s3, self.root / "loser", clock=clock)
            claim_key = slot.claim_key(HOST, OBSERVE_1)
            fired, rival_result = [], []

            def race(fake, put):
                # A second host process wins the create-only claim, executes
                # and seals its receipt between our read and our claim write.
                if put["Key"] == claim_key and not fired:
                    fired.append(True)
                    rival_result.append(rival.process(delivery))

            self.s3.before_put = race
            loser_result = agent.process(delivery)
            self.s3.before_put = None

        self.assertEqual(rival_result[0]["state"], "succeeded", rival_result)
        self.assertNotEqual(loser_result.get("state"), "succeeded", loser_result)
        # Both attempted the claim; the CAS stored exactly one version.
        self.assertEqual(self.writes(claim_key), 2)
        self.assertEqual(len(self.s3.objects[claim_key]), 1)
        self.assertEqual(len(self.s3.objects[slot.receipt_key(HOST, OBSERVE_1)]), 1)
        self.assertEqual(self.writes(slot.receipt_key(HOST, OBSERVE_1)), 1)
        self.assertEqual(len(rival_calls), 1)
        self.assertEqual(calls, [])

    def test_composite_render_is_deterministic_for_the_same_input(self):
        # a12_stage_prepare only refuses a non-sandbox target in
        # _sandbox_control; that guard has its own tests in
        # test_a12_stage_prepare.py, so it is replaced here by the loaded hp.
        with mock.patch.object(a12_stage_prepare, "_sandbox_control",
                               return_value=hp), \
                mock.patch("socket.socket.connect", _refuse), \
                mock.patch.object(subprocess, "Popen", _refuse):
            first = self.render("first")
            second = self.render("second")
        self.assertEqual(first, second)
        raw, manifest, measurements = first
        self.assertEqual(measurements["composite_digest"],
                         hashlib.sha256(raw).hexdigest())
        self.assertEqual(measurements["composite_bytes"], len(raw))
        self.assertEqual(measurements["manifest_digest"],
                         hashlib.sha256(manifest).hexdigest())


def load_tests(loader, standard_tests, pattern):
    # The base class carries the shared fixture builder, not its own tests.
    return unittest.TestSuite(StageSegmentTests(name) for name in (
        "test_observe_stage_observe_segment",
        "test_concurrent_claim_admits_one_writer_and_one_receipt",
        "test_composite_render_is_deterministic_for_the_same_input"))


if __name__ == "__main__":
    unittest.main()
