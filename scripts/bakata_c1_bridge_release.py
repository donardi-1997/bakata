"""First guarded release handoff from a separately enrolled, fenced runtime.

Candidate callable only. This does not install the MU bridge, stop/start
WordPress for maintenance, issue policies, or expose a production CLI.
The maintenance caller must persist the prepared descriptor BEFORE closing
the access fence, enroll the reviewed bridge with WP stopped, then restart
only the verified original. Until an outer receipt exists an interruption
is manual reconciliation, not ordinary boot or automatic release recovery.
"""
import contextlib
import datetime as dt
import os
from pathlib import Path

import bakata_c1_backup_evidence as backup
import bakata_c1_bridge_evidence as evidence
import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer
import bakata_prod_upstream as up
from bakata_c1_access_fence import AccessFence
from bakata_c1_boot_handoff import require_runtime_unit_ready
from bakata_c1_descriptor import PreparedStore, read_outer, require_boot_clear
from bakata_c1_fenced_release import fenced_install, fenced_recover
from bakata_c1_native_backend import NativeBackend
from bakata_c1_terminal_archive import TerminalArchive, digest


class ReviewedBridge:
    """Bind the immutable prepared descriptor and policy snapshot across calls."""
    def __init__(self, *, prepared, ledger, backend, fence):
        self.prepared=j.validate(prepared)
        j.require(prepared["phase"]=="prepared","c1-bridge-handoff-not-prepared")
        self.ledger,self.backend,self.fence=ledger,backend,fence
        self.tx=prepared["transaction"]
        self.archive=TerminalArchive(ledger,prepared)
        j.require(PreparedStore(ledger).read(self.tx)==prepared,
                  "c1-bridge-handoff-descriptor-drift")
        self.review=evidence.read_review(prepared)

    def record(self):
        row=self.ledger.read()
        archived=self.archive.read()
        if archived is not None:
            receipt=read_outer(self.backend.outer_path)
            j.require(receipt is not None and receipt.get("c1_transaction")==self.tx
                      and digest(receipt)==archived["outer_sha256"]
                      and (row is None or row==archived["record"]),
                      "c1-bridge-handoff-archive-drift")
            row=archived["record"]
        row=row or self.prepared
        evidence.binding(row,self.prepared)
        return row

    def static(self):
        self.fence.verify_closed(self.tx)
        require_runtime_unit_ready(self.fence)
        row=self.record()
        j.require(evidence.verify_static(row,self.backend)==self.review,
                  "c1-bridge-handoff-policy-drift")

    def live(self,row):
        self.static()
        j.require(row==self.record(),"c1-bridge-handoff-live-record-drift")
        result=evidence.collect(row,self.backend)
        self.static()
        j.require(row==self.record(),"c1-bridge-handoff-live-record-drift")
        return result


def _host_lock():
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-bridge-handoff-wrong-host")
    j.require(outer.LOCK.is_file() and not outer.LOCK.is_symlink(),
              "c1-bridge-handoff-lock-unavailable")
    return outer.operations_lock()


def _session(transaction):
    j.require(j.is_id(transaction),"invalid-correlation")
    ledger=j.Journal()
    backend=NativeBackend()
    fence=AccessFence(ledger)
    j.require(outer.activation_state(outer.ACTIVATION)=="active",
              "c1-bridge-handoff-activation-pending")
    fence.verify_closed(transaction)
    prepared=PreparedStore(ledger).read(transaction)
    return ReviewedBridge(prepared=prepared,ledger=ledger,backend=backend,fence=fence)


def execute_enrolled(*, sha, transaction, migration_policy, smoke):
    """Consume only the already-enrolled, still-closed maintenance handoff.

    The reviewed caller supplies the existing release-specific migration
    resolver and private smoke. No caller-provided containment bypass.
    """
    j.require(isinstance(sha,str) and outer.SHA_TEXT.fullmatch(sha)
              and j.is_id(transaction) and callable(migration_policy) and callable(smoke),
              "c1-bridge-handoff-invalid-input")
    with _host_lock():
        session=_session(transaction)
        prepared=session.prepared
        release=up.RELEASES/prepared["new_release"]
        j.require(release.name.split("-",1)[0]==sha,"c1-bridge-handoff-sha-drift")
        require_boot_clear(ledger=session.ledger,outer_path=session.backend.outer_path,
                           marker=outer.MARKER,policy_present=True,
                           current=session.backend.current.resolve(strict=True))
        j.require(session.record()==prepared and session.archive.read() is None,
                  "c1-bridge-handoff-not-fresh")
        session.static()
        now=dt.datetime.now(dt.timezone.utc)
        b=session.review[0]["backup"]
        restored=backup.verify(b["name"],b["manifest_sha256"],b["receipt_sha256"],
                               now=now,fresh=True)
        migration=migration_policy(release)
        j.require(migration in ("no-data-change","backward-compatible"),
                  "migration-policy-unverified")
        def containment():
            session.static()
            j.require(migration_policy(release)==migration,"c1-bridge-handoff-migration-drift")
        result=fenced_install(prepared=prepared,ledger=session.ledger,backend=session.backend,
                    backup=restored,marker=outer.MARKER,activation=outer.ACTIVATION,
                    migration_policy=migration,lock_factory=contextlib.nullcontext,
                    verify_containment=containment,smoke=smoke,now=now,
                    fence_factory=lambda ledger:session.fence,verify_live=session.live,
                    preclosed=True)
        j.require(result["state"]=="succeeded","c1-bridge-handoff-not-terminal")
        return dict(result,commercial_recovery_verified=False)


def recover_enrolled(*, transaction, migration_policy, smoke):
    """Warm recovery of an outer-bound bridge release, not pre-receipt maintenance.

    No fresh backup requirement on recovery: retain the already committed
    outer decision and exact originally reviewed release pair. Cold boot and
    pre-receipt maintenance recovery are not wired by this callable.
    """
    j.require(j.is_id(transaction) and callable(migration_policy) and callable(smoke),
              "c1-bridge-handoff-invalid-input")
    with _host_lock():
        session=_session(transaction)
        receipt=read_outer(session.backend.outer_path)
        j.require(receipt is not None and receipt.get("c1_transaction")==transaction
                  and receipt.get("migration_policy") in ("no-data-change","backward-compatible"),
                  "c1-bridge-handoff-recovery-unbound")
        release=up.RELEASES/session.prepared["new_release"]
        def containment():
            session.static()
            j.require(migration_policy(release)==receipt["migration_policy"],
                      "c1-bridge-handoff-migration-drift")
        containment()
        return fenced_recover(ledger=session.ledger,backend=session.backend,
                    marker=outer.MARKER,activation=outer.ACTIVATION,
                    lock_factory=contextlib.nullcontext,verify_containment=containment,
                    smoke=smoke,cold=False,fence_factory=lambda ledger:session.fence,
                    verify_live=session.live)
