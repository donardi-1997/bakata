"""Initial C1 activation coordinator. No production CLI or native backend.

The backend must validate exact legacy and candidate profiles, shared volumes,
all infrastructure identities and the unchanged release pointer before every
mutation. It must never infer ownership from names. The caller must provide
reviewed containment and backup/activation preflight; no automatic authority.
"""
from pathlib import Path
import os

import bakata_c1_initial_activation as a
import bakata_c1_swap_journal as j
from bakata_c1_access_fence import AccessFence
from bakata_c1_boot_handoff import require_runtime_unit_ready
from bakata_c1_descriptor import OUTER, MARKER, read_outer


class InitialExecutor:
    def __init__(self, ledger, backend, *, lock_factory, preflight,
                 verify_containment, fence_factory=AccessFence, checkpoint=None,
                 outer_path=OUTER, outer_marker=MARKER, verify_live=None):
        j.require(all(callable(x) for x in (lock_factory,preflight,verify_containment)),
                  "c1-initial-verifiers-required")
        self.ledger,self.backend=ledger,backend
        self.lock_factory,self.preflight=lock_factory,preflight
        self.containment=verify_containment
        j.require(verify_live is None or callable(verify_live), "c1-initial-live-verifier-invalid")
        self.verify_live=verify_live
        self.outer_path,self.outer_marker=Path(outer_path),Path(outer_marker)
        self.fence=fence_factory(ledger)
        self.checkpoint=checkpoint or (lambda phase:None)

    def archive(self, tx):
        j.require(j.is_id(tx),"c1-initial-transaction-invalid")
        owner=self.ledger
        class Archive(a.ActivationJournal):
            def custody(self):
                owner.custody()
        return Archive(owner.path.parent/("terminal-initial-"+tx+".json"))

    def inventory(self,row):
        data=self.backend.inventory(row)
        plan=a.recovery_plan(row,**data)
        j.require(plan["state"] in ("rollback-required","verify-committed"),
                  plan.get("reason","c1-initial-reconciliation-required"))
        return data,plan["state"]

    def require_exclusive_initial(self):
        # The lock is shared by release and initial activation writers.
        # Never infer absence from a dangling symlink or a nonterminal receipt.
        sibling=self.ledger.path.parent/j.JOURNAL.name
        j.require(not sibling.exists() and not sibling.is_symlink(),
                  "c1-initial-swap-pending")
        j.require(not self.outer_marker.exists() and not self.outer_marker.is_symlink(),
                  "c1-initial-outer-marker-pending")
        receipt=read_outer(self.outer_path)
        j.require(receipt is None or receipt.get("state") in ("succeeded","rolled-back"),
                  "c1-initial-outer-receipt-pending")

    def guard(self,row):
        self.require_exclusive_initial()
        self.fence.verify_closed(row["transaction"])
        self.containment(row)

    def mutate(self,row,fn,*args):
        self.guard(row)
        self.inventory(row)
        return fn(*args,row)

    def activate(self,prepared):
        a.validate(prepared)
        j.require(prepared["phase"]=="prepared","c1-initial-not-prepared")
        with self.lock_factory():
            self.ledger.custody()
            self.require_exclusive_initial()
            tx=prepared["transaction"]
            j.require(self.ledger.read() is None and self.archive(tx).read() is None,
                      "c1-initial-transaction-exists")
            j.require(not self.fence.path.exists() and not self.fence.path.is_symlink(),
                      "c1-initial-fence-present")
            data,_=self.inventory(prepared)
            old=prepared["original_id"]
            j.require(data["slots"]==dict(canonical=old,previous=None,next=None)
                      and data["policy"] is None,"c1-initial-legacy-profile-required")
            self.preflight(prepared)
            self.containment(prepared)
            # Retain the live, checked template in memory only.
            self.backend.capture_original(prepared)
            row=self.ledger.begin(prepared)
            self.checkpoint("prepared")
            self.fence.close(tx)
            self.check_live(row,old)
            self.mutate(row,self.backend.park_original,old)
            self.checkpoint("after-park")
            candidate=self.mutate(row,self.backend.create_candidate)
            self.checkpoint("after-create-before-record")
            row=self.ledger.transition(row,"candidate-recorded",candidate)
            self.checkpoint("candidate-recorded")
            self.mutate(row,self.backend.attach_promote,candidate)
            self.mutate(row,self.backend.replace_policy,None,a.expected_policy(row))
            self.checkpoint("after-policy-before-record")
            row=self.ledger.transition(row,"policy-installed")
            self.mutate(row,self.backend.start_candidate,candidate)
            self.mutate(row,self.backend.verify_candidate,candidate)
            self.check_live(row,candidate)
            row=self.ledger.transition(row,"verified")
            self.checkpoint("verified")
            data,_=self.inventory(row)
            j.require(data["slots"]==dict(canonical=candidate,previous=old,next=None)
                      and data["policy"]==a.expected_policy(row),"c1-initial-verified-drift")
            self.guard(row)
            row=self.ledger.transition(row,"committed")
            self.checkpoint("committed")
            return self._finish(row)

    def recover(self,transaction,*,cold=False,defer_reopen=False):
        """Cold boot recovery may defer access; never wait on dependent units."""
        j.require(not defer_reopen or cold,"c1-initial-defer-requires-cold")
        with self.lock_factory():
            self.ledger.custody()
            self.require_exclusive_initial()
            row=self.ledger.read()
            archived=self.archive(transaction).read()
            j.require(row is not None or archived is not None,"c1-initial-recovery-unbound")
            if row is not None:
                j.require(row["transaction"]==transaction and (archived is None or archived==row),
                          "c1-initial-recovery-drift")
            if defer_reopen and row is None:
                j.require(self.fence.bound(transaction),"c1-initial-boot-unbound-archive")
            row=row or archived
            self.preflight(row)
            # Reestablish the fence even after an interruption between journal
            # creation and latch creation. No Docker mutation before this.
            if defer_reopen:
                # A runtime oneshot must not enqueue stop/start jobs on its
                # dependents. They must already be inactive and job-free.
                self.fence.seal(transaction)
            else:
                self.fence.close(transaction)
            self.guard(row)
            if cold:
                self.backend.prepare_cold_recovery(row,archived=archived is not None)
                self.guard(row)
            self.inventory(row)
            return self._finish(row,defer_reopen=defer_reopen)

    def reopen_after_boot(self,transaction):
        """Post-boot only: no Docker mutation, no replay, no latch recreation."""
        with self.lock_factory():
            self.ledger.custody()
            self.require_exclusive_initial()
            require_runtime_unit_ready(self.fence)
            self.fence.verify_closed(transaction)
            row=self.archive(transaction).read()
            j.require(row is not None and row["transaction"]==transaction
                      and self.ledger.read() is None,"c1-initial-boot-terminal-required")
            self.preflight(row)
            def terminal():
                require_runtime_unit_ready(self.fence)
                j.require(self.ledger.read() is None and self.archive(transaction).read()==row,
                          "c1-initial-terminal-archive-drift")
                self._verify_terminal(row)
                require_runtime_unit_ready(self.fence)
            self.fence.reopen(transaction,validate_terminal=terminal)
            return self._result(row,access="open")

    def check_live(self,row,identity):
        if self.verify_live is not None:
            self.guard(row)
            self.verify_live(row,identity)
            self.guard(row)

    def _verify_terminal(self,row):
        self.guard(row)
        data,state=self.inventory(row)
        committed=row["phase"]=="committed"
        selected=row["candidate_id"] if committed else row["original_id"]
        policy=a.expected_policy(row) if committed else None
        j.require(data["slots"]==dict(canonical=selected,previous=None,next=None)
                  and data["policy"]==policy,"c1-initial-terminal-drift")
        if committed:
            self.backend.verify_candidate(selected,row)
        else:
            self.backend.verify_original(selected,row)
        self.check_live(row,selected)
        self.guard(row)
        final,_=self.inventory(row)
        j.require(final==data,"c1-initial-terminal-inventory-drift")
        return selected

    def _finish(self,row,*,defer_reopen=False):
        tx=row["transaction"]
        archive=self.archive(tx)
        saved=archive.read()
        if saved is None:
            data,state=self.inventory(row)
            old,new=row["original_id"],row["candidate_id"]
            if state=="rollback-required":
                if new is not None and new in data["slots"].values():
                    self.mutate(row,self.backend.stop_candidate,new)
                if data["policy"] is not None:
                    self.mutate(row,self.backend.replace_policy,data["policy"],None)
                if new is not None and new in data["slots"].values():
                    self.mutate(row,self.backend.remove_candidate,new)
                self.mutate(row,self.backend.restore_original,old)
                self.mutate(row,self.backend.start_original,old)
            else:
                self.mutate(row,self.backend.verify_candidate,new)
                self.check_live(row,new)
                if data["slots"]["previous"]==old:
                    self.mutate(row,self.backend.retire_original,old)
            self._verify_terminal(row)
            j.require(self.ledger.read()==row,"c1-initial-active-record-drift")
            archive._write(row,None)
            self.checkpoint("archive-sealed")
        else:
            j.require(saved==row,"c1-initial-archive-drift")
            # A terminal archive prohibits replay of mutation operations.
            self._verify_terminal(row)
        active=self.ledger.read()
        j.require(active is None or active==row,"c1-initial-active-record-drift")
        if active is not None:
            self.ledger.path.unlink()
        self.fence.sync()
        j.require(self.ledger.read() is None and archive.read()==row,
                  "c1-initial-terminal-clear-unverified")
        self.checkpoint("archive-cleared")
        def terminal():
            j.require(self.ledger.read() is None and archive.read()==row,
                      "c1-initial-terminal-archive-drift")
            self._verify_terminal(row)
        if defer_reopen:
            terminal()
            return self._result(row,access="closed")
        self.fence.reopen(tx,validate_terminal=terminal)
        return self._result(row)

    @staticmethod
    def _result(row,*,access=None):
        result={"state":"committed" if row["phase"]=="committed" else "rolled-back",
                "transaction":row["transaction"],
                "wordpress_id":row["candidate_id"] if row["phase"]=="committed" else row["original_id"],
                "commercial_recovery_verified":False}
        if access is not None:
            result["access"]=access
        return result
