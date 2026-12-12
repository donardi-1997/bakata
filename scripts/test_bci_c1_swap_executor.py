"""Executable transaction model. Real Docker backend proof is a separate gate."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import bakata_c1_swap_journal as c1
from bakata_c1_swap_executor import Swap, DockerIdentity
from test_bci_c1_swap_journal import record, ident, outer_receipt, plan


class Interrupted(BaseException):
    pass


class Backend:
    def __init__(self, row):
        self.slots = {"canonical": ident(2), "previous": None, "next": None}
        self.policy = copy.deepcopy(row["old_policy"])
        self.pointer = row["new_release"]
        self.outer = outer_receipt(row)
        self.events = []

    def inventory(self, row):
        p = row["old_policy"]
        return dict(slots=dict(self.slots), policy=dict(self.policy),
                    pointer_release=self.pointer, outer=dict(self.outer),
                    database_id=row["database_id"], gateway_id=p["gateway_id"],
                    base_network_id=row["base_network_id"], app_network_id=p["app_network_id"],
                    outbound_network_id=p["outbound_network_id"])

    def verify_original(self, row):
        assert self.slots["canonical"] == ident(2) and self.policy == row["old_policy"]
        self.events.append("verify-original")

    def detach_and_park(self, identity, row):
        assert identity == self.slots["canonical"]
        self.slots.update(canonical=None, previous=identity)

    def create_candidate(self, row):
        self.slots["next"] = ident(9)
        return ident(9)

    def attach_and_promote(self, identity, row):
        assert self.slots["next"] == identity
        self.slots.update(canonical=identity, next=None)

    def replace_policy(self, previous, policy, row):
        assert self.policy == previous
        self.policy = copy.deepcopy(policy)

    def start(self, identity, row):
        assert self.slots["canonical"] == identity

    def verify_candidate(self, row):
        assert self.slots["canonical"] == row["candidate_id"]
        assert self.policy == dict(row["old_policy"], wordpress_id=row["candidate_id"])
        self.events.append("verify-candidate")

    def remove_candidate(self, identity, row):
        assert identity == row["candidate_id"]
        for slot in self.slots:
            if self.slots[slot] == identity:
                self.slots[slot] = None
        self.events.append("remove-candidate")

    def restore_original(self, identity, row):
        assert identity == ident(2)
        self.slots.update(canonical=identity, previous=None)

    def retire_previous(self, identity, row):
        assert identity == self.slots["previous"] == ident(2)
        assert row["phase"] == "committed"
        self.slots["previous"] = None
        self.events.append("retire-previous")


@unittest.skipUnless(os.name == "posix", "POSIX durable swap journal")
class SwapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.row = record()
        self.ledger = c1.Journal(Path(self.tmp.name)/"transaction.json")
        self.backend = Backend(self.row)

    def test_staged_candidate_keeps_previous_until_outer_commit(self):
        swap = Swap(self.ledger, self.backend)
        result = swap.stage(self.row)
        self.assertEqual(result["phase"], "verified")
        self.assertEqual(self.backend.slots["previous"], ident(2))
        with self.assertRaisesRegex(ValueError, "outer-pointer-rollback-required"):
            swap.recover()
        self.backend.outer = outer_receipt(self.row, "succeeded")
        result = swap.recover()
        self.assertEqual(result["state"], "committed")
        self.assertEqual(self.ledger.read()["phase"], "committed")
        self.assertEqual(swap.recover(), result)
        self.assertEqual(self.backend.events.count("retire-previous"), 1)

    def test_rollback_after_stage_restores_original(self):
        swap = Swap(self.ledger, self.backend)
        swap.stage(self.row)
        self.backend.pointer = self.row["old_release"]
        result = swap.recover()
        self.assertEqual(result["state"], "rolled-back")
        self.assertEqual(self.backend.slots["canonical"], ident(2))
        self.assertEqual(self.backend.policy, self.row["old_policy"])
        self.assertNotIn("retire-previous", self.backend.events)
        self.assertEqual(swap.recover(), result)

    def test_crash_after_detach_recovers_original(self):
        def crash(phase):
            if phase == "after-detach":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            Swap(self.ledger, self.backend, crash).stage(self.row)
        self.backend.pointer = self.row["old_release"]
        self.assertEqual(Swap(self.ledger, self.backend).recover()["state"], "rolled-back")

    def test_unknown_candidate_before_record_blocks_without_deletion(self):
        def crash(phase):
            if phase == "after-create-before-record":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            Swap(self.ledger, self.backend, crash).stage(self.row)
        self.backend.pointer = self.row["old_release"]
        with self.assertRaisesRegex(ValueError, "unknown-container"):
            Swap(self.ledger, self.backend).recover()
        self.assertNotIn("remove-candidate", self.backend.events)

    def test_crash_after_policy_recovers_original(self):
        def crash(phase):
            if phase == "after-policy-before-record":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            Swap(self.ledger, self.backend, crash).stage(self.row)
        self.backend.pointer = self.row["old_release"]
        self.assertEqual(Swap(self.ledger, self.backend).recover()["state"], "rolled-back")

    def test_crash_after_inner_commit_retires_only_after_reverify(self):
        Swap(self.ledger, self.backend).stage(self.row)
        self.backend.outer = outer_receipt(self.row, "succeeded")
        def crash(phase):
            if phase == "committed":
                raise Interrupted()
        with self.assertRaises(Interrupted):
            Swap(self.ledger, self.backend, crash).recover()
        self.assertEqual(self.backend.slots["previous"], ident(2))
        self.assertEqual(Swap(self.ledger, self.backend).recover()["state"], "committed")


class DockerIdentityTests(unittest.TestCase):
    def test_mutations_use_exact_ids_and_refuse_foreign_profile(self):
        row = record()
        info = {"Id": ident(2), "State": {"Running": False},
                "NetworkSettings": {"Networks": {}}, "Name": "/original"}
        run, inspect, validate = Mock(), Mock(return_value=info), Mock()
        docker = DockerIdentity(run, inspect, validate)
        docker.connect(ident(2), row, "original", c1.up.NETWORK, row["base_network_id"], row["base_ip"])
        run.assert_called_once_with("network", "connect", "--ip", row["base_ip"], row["base_network_id"], ident(2))
        run.reset_mock()
        with self.assertRaises(ValueError):
            docker.remove_stopped(ident(99), row, "original")
        validate.side_effect = ValueError("profile-drift")
        with self.assertRaises(ValueError):
            docker.remove_stopped(ident(2), row, "original")
        run.assert_not_called()

    def test_idempotent_restore_does_not_mutate_running_original(self):
        row = record()
        info = {"Id": ident(2), "Name": "/" + c1.up.WP, "State": {"Running": True},
                "NetworkSettings": {"Networks": {c1.up.NETWORK: {
                    "NetworkID": row["base_network_id"], "IPAddress": row["base_ip"],
                    "IPAMConfig": {"IPv4Address": row["base_ip"]}}}}}
        run = Mock()
        docker = DockerIdentity(run, Mock(return_value=info), Mock())
        docker.rename(ident(2), row, "original", c1.up.WP)
        docker.connect(ident(2), row, "original", c1.up.NETWORK, row["base_network_id"], row["base_ip"])
        docker.start(ident(2), row, "original")
        run.assert_not_called()
        with self.assertRaises(ValueError):
            docker.rename(ident(2), row, "original", c1.up.WP + "-c1-previous")
        info["NetworkSettings"]["Networks"][c1.up.NETWORK]["NetworkID"] = ""
        with self.assertRaises(ValueError):
            docker.connect(ident(2), row, "original", c1.up.NETWORK, row["base_network_id"], row["base_ip"])
        info["State"]["Running"] = False
        docker.connect(ident(2), row, "original", c1.up.NETWORK, row["base_network_id"], row["base_ip"])
        run.assert_not_called()

    def test_never_remove_running_container(self):
        run = Mock()
        docker = DockerIdentity(run, Mock(return_value={"Id": ident(2), "State": {"Running": True}}), Mock())
        with self.assertRaisesRegex(ValueError, "requires-stopped"):
            docker.remove_stopped(ident(2), record(), "original")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
