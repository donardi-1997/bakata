"""Exercise real durable journal with synthetic backend, never live Docker."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import bakata_c1_initial_activation as a
from bakata_c1_initial_executor import InitialExecutor
from test_bci_c1_initial_activation import initial
from test_bci_c1_swap_journal import ident


class Interrupted(Exception):
    pass


class Fence:
    def __init__(self,ledger):
        self.path=ledger.path.parent/"access-fence"
    def close(self,tx):
        self.path.write_text(tx)
    def bound(self,tx):
        return self.path.exists() and self.path.read_text()==tx
    def seal(self,tx):
        if not self.path.exists():
            self.path.write_text(tx)
        assert self.bound(tx)
    def verify_closed(self,tx):
        if not self.path.exists() or self.path.read_text()!=tx:
            raise ValueError("fence-not-closed")
    def sync(self):
        pass
    def reopen(self,tx,*,validate_terminal):
        self.verify_closed(tx)
        validate_terminal()
        self.path.unlink()


class Backend:
    def __init__(self,row):
        self.old,self.new=row["original_id"],ident(9)
        self.slots=dict(canonical=self.old,previous=None,next=None)
        self.policy=None
        self.running=self.old
        self.events=[]
    def inventory(self,row):
        return dict({k:row[k] for k in ("database_id","gateway_id","gateway_image",
                   "base_network_id","app_network_id","outbound_network_id")},
                   slots=dict(self.slots),policy=self.policy,pointer_release=row["release"])
    def capture_original(self,row):
        assert self.running==self.old
    def park_original(self,identity,row):
        assert identity==self.old
        self.running=None
        self.slots=dict(canonical=None,previous=identity,next=None)
        self.events.append("park")
    def create_candidate(self,row):
        assert self.running is None
        self.slots["next"]=self.new
        self.events.append("create")
        return self.new
    def attach_promote(self,identity,row):
        assert identity==self.new and self.running is None
        self.slots.update(canonical=identity,next=None)
        self.events.append("promote")
    def replace_policy(self,previous,new,row):
        assert self.policy==previous
        self.policy=new
        self.events.append("policy")
    def start_candidate(self,identity,row):
        assert identity==self.new and self.running is None
        self.running=identity
        self.events.append("start-new")
    def verify_candidate(self,identity,row):
        assert self.running==identity==self.new
    def stop_candidate(self,identity,row):
        assert identity==self.new
        if self.running==identity:
            self.running=None
        self.events.append("stop-new")
    def remove_candidate(self,identity,row):
        assert identity==self.new and self.running!=identity and self.policy is None
        for slot in self.slots:
            if self.slots[slot]==identity:
                self.slots[slot]=None
        self.events.append("remove-new")
    def restore_original(self,identity,row):
        assert identity==self.old
        self.slots=dict(canonical=identity,previous=None,next=None)
        self.events.append("restore")
    def start_original(self,identity,row):
        assert identity==self.old and self.running in (None,identity)
        self.running=identity
        self.events.append("start-old")
    def verify_original(self,identity,row):
        assert self.running==identity==self.old
    def retire_original(self,identity,row):
        assert identity==self.old and self.running==self.new and row["phase"]=="committed"
        self.slots["previous"]=None
        self.events.append("retire")


@unittest.skipUnless(os.name == "posix", "POSIX durable initial activation journal")
class InitialExecutorTests(unittest.TestCase):
    def fixture(self,phase=None,verify_live=None):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        row=initial()
        ledger=a.ActivationJournal(root/"initial-activation.json")
        backend=Backend(row)
        def checkpoint(at):
            if at==phase:
                raise Interrupted(at)
        def executor(check=None):
            return InitialExecutor(ledger,backend,lock_factory=contextlib.nullcontext,
                preflight=lambda row:None,verify_containment=lambda row:None,
                fence_factory=Fence,checkpoint=check,verify_live=verify_live,
                outer_path=root/"outer.json",outer_marker=root/"installation-in-progress")
        return row,ledger,backend,executor(checkpoint),executor()

    def test_success_archives_before_reopen(self):
        row,ledger,b,x,_=self.fixture()
        result=x.activate(row)
        self.assertEqual(result["state"],"committed")
        self.assertEqual(b.running,b.new)
        self.assertIsNone(ledger.read())
        self.assertEqual(x.archive(row["transaction"]).read()["phase"],"committed")
        self.assertFalse(x.fence.path.exists())

    def test_before_commit_rolls_back(self):
        for phase in ("prepared","after-park","candidate-recorded","after-policy-before-record","verified"):
            with self.subTest(phase=phase):
                row,ledger,b,x,recover=self.fixture(phase)
                with self.assertRaises(Interrupted):
                    x.activate(row)
                result=recover.recover(row["transaction"])
                self.assertEqual(result["state"],"rolled-back")
                self.assertEqual(b.running,b.old)
                self.assertIsNone(b.policy)
                self.assertNotIn("retire",b.events)
                self.assertIsNone(ledger.read())

    def test_unknown_unrecorded_candidate_stays_fenced(self):
        row,ledger,b,x,recover=self.fixture("after-create-before-record")
        with self.assertRaises(Interrupted):
            x.activate(row)
        events=list(b.events)
        with self.assertRaisesRegex(ValueError,"unknown-container"):
            recover.recover(row["transaction"])
        self.assertEqual(b.events,events)
        self.assertTrue(x.fence.path.exists())
        self.assertIsNotNone(ledger.read())

    def test_commit_survives_interruption(self):
        row,ledger,b,x,recover=self.fixture("committed")
        with self.assertRaises(Interrupted):
            x.activate(row)
        self.assertEqual(recover.recover(row["transaction"])["state"],"committed")
        self.assertEqual(b.running,b.new)
        self.assertEqual(b.events.count("retire"),1)

    def test_terminal_archive_never_replays_mutation(self):
        for phase in ("archive-sealed","archive-cleared"):
            with self.subTest(phase=phase):
                row,ledger,b,x,recover=self.fixture(phase)
                with self.assertRaises(Interrupted):
                    x.activate(row)
                events=list(b.events)
                self.assertEqual(recover.recover(row["transaction"])["state"],"committed")
                self.assertEqual(b.events,events)
                self.assertFalse(x.fence.path.exists())

    def test_cold_boot_defers_reopen_then_postboot_verifies_only(self):
        row,ledger,b,x,recover=self.fixture("verified")
        tx=row["transaction"]
        with self.assertRaises(Interrupted):
            x.activate(row)
        b.prepare_cold_recovery=Mock()
        result=recover.recover(tx,cold=True,defer_reopen=True)
        self.assertEqual(result["access"],"closed")
        self.assertEqual(result["state"],"rolled-back")
        self.assertIsNone(ledger.read())
        self.assertTrue(recover.fence.bound(tx))
        events=list(b.events)
        with patch("bakata_c1_initial_executor.require_runtime_unit_ready") as ready:
            opened=recover.reopen_after_boot(tx)
        self.assertEqual(opened["access"],"open")
        self.assertGreaterEqual(ready.call_count,2)
        self.assertEqual(events,b.events)
        self.assertFalse(recover.fence.path.exists())

    def test_postboot_refuses_pending_or_unready(self):
        row,ledger,b,x,recover=self.fixture("committed")
        tx=row["transaction"]
        with self.assertRaises(Interrupted):
            x.activate(row)
        with patch("bakata_c1_initial_executor.require_runtime_unit_ready"):
            with self.assertRaisesRegex(ValueError,"boot-terminal-required"):
                recover.reopen_after_boot(tx)
        b.prepare_cold_recovery=Mock()
        recover.recover(tx,cold=True,defer_reopen=True)
        with patch("bakata_c1_initial_executor.require_runtime_unit_ready",
                   side_effect=ValueError("unit-not-ready")):
            with self.assertRaisesRegex(ValueError,"unit-not-ready"):
                recover.reopen_after_boot(tx)
        self.assertTrue(recover.fence.bound(tx))
        self.assertIsNone(ledger.read())

    def test_boot_does_not_recreate_latch_for_historical_archive(self):
        row,ledger,b,x,recover=self.fixture()
        x.activate(row)
        b.prepare_cold_recovery=Mock()
        with self.assertRaisesRegex(ValueError,"boot-unbound-archive"):
            recover.recover(row["transaction"],cold=True,defer_reopen=True)
        b.prepare_cold_recovery.assert_not_called()
        self.assertFalse(recover.fence.path.exists())

    def test_defer_requires_explicit_cold_recovery(self):
        row,ledger,b,x,recover=self.fixture()
        with self.assertRaisesRegex(ValueError,"defer-requires-cold"):
            recover.recover(row["transaction"],defer_reopen=True)

    def test_initial_refuses_other_pending_transactions(self):
        for name in ("transaction.json","installation-in-progress","outer.json"):
            with self.subTest(name=name):
                row,ledger,b,x,recover=self.fixture()
                path=ledger.path.parent/name
                if name=="outer.json":
                    path.write_text(json.dumps({"schema":"bakata-prod-release-receipt-v1",
                                                "state":"verifying"}))
                    path.chmod(0o600)
                else:
                    path.symlink_to(ledger.path.parent/"missing")
                with self.assertRaisesRegex(ValueError,"c1-initial-.*-pending"):
                    x.activate(row)
                self.assertIsNone(ledger.read())
                self.assertEqual(b.events,[])
                self.assertFalse(x.fence.path.exists())

    def test_recovery_refuses_concurrent_swap_before_mutation(self):
        row,ledger,b,x,recover=self.fixture("verified")
        with self.assertRaises(Interrupted):
            x.activate(row)
        (ledger.path.parent/"transaction.json").touch()
        events=list(b.events)
        with self.assertRaisesRegex(ValueError,"swap-pending"):
            recover.recover(row["transaction"])
        self.assertEqual(b.events,events)
        self.assertTrue(recover.fence.bound(row["transaction"]))

    def test_unknown_transaction_refused(self):
        row,ledger,b,x,recover=self.fixture("prepared")
        with self.assertRaises(Interrupted):
            x.activate(row)
        with self.assertRaisesRegex(ValueError,"recovery-drift"):
            recover.recover(ident(10))
        self.assertEqual(b.events,[])

    def test_live_probe_never_runs_on_stopped_runtime(self):
        events=[]
        def live(row,identity):
            self.assertEqual(b.running,identity)
            self.assertTrue(x.fence.bound(row["transaction"]))
            events.append(identity)
        row,ledger,b,x,_=self.fixture(verify_live=live)
        self.assertEqual(x.activate(row)["state"],"committed")
        self.assertEqual(events[0],b.old)
        self.assertTrue(all(identity==b.new for identity in events[1:]))
        self.assertGreaterEqual(len(events),4)

    def test_initial_probe_failure_stays_fenced_without_mutation(self):
        row,ledger,b,x,_=self.fixture(verify_live=Mock(side_effect=ValueError("live-denied")))
        with self.assertRaisesRegex(ValueError,"live-denied"):
            x.activate(row)
        self.assertEqual(b.events,[])
        self.assertTrue(x.fence.bound(row["transaction"]))
        self.assertEqual(ledger.read()["phase"],"prepared")

    def test_candidate_probe_failure_preserves_original_for_recovery(self):
        def live(row,identity):
            if identity==b.new:
                raise ValueError("candidate-live-denied")
        row,ledger,b,x,recover=self.fixture(verify_live=live)
        with self.assertRaisesRegex(ValueError,"candidate-live-denied"):
            x.activate(row)
        self.assertEqual(ledger.read()["phase"],"policy-installed")
        self.assertNotIn("retire",b.events)
        self.assertTrue(x.fence.bound(row["transaction"]))
        self.assertEqual(recover.recover(row["transaction"])["state"],"rolled-back")
        self.assertEqual(b.running,b.old)

    def test_terminal_probe_failure_keeps_fence_and_committed_record(self):
        def live(row,identity):
            if row["phase"]=="committed":
                raise ValueError("terminal-live-denied")
        row,ledger,b,x,_=self.fixture(verify_live=live)
        with self.assertRaisesRegex(ValueError,"terminal-live-denied"):
            x.activate(row)
        self.assertEqual(ledger.read()["phase"],"committed")
        self.assertTrue(x.fence.bound(row["transaction"]))
        self.assertNotIn("retire",b.events)


if __name__=="__main__":
    unittest.main()
