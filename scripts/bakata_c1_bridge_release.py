"""First guarded release handoff from a separately enrolled, fenced runtime.

Candidate callable only. This does not install the MU bridge, stop/start
WordPress for maintenance, issue policies, or expose a production CLI.
The maintenance caller must persist the prepared descriptor BEFORE closing
the access fence, enroll the reviewed bridge with WP stopped, then restart
only the verified original. The durable ready intent binds the pre-receipt
handoff; an orphan installation marker remains explicit reconciliation.
"""
import contextlib
import datetime as dt
import os
import stat
from pathlib import Path

import bakata_c1_backup_evidence as backup
import bakata_c1_bridge_evidence as evidence
import bakata_c1_bridge_maintenance as maintenance
import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer
import bakata_prod_upstream as up
from bakata_c1_access_fence import AccessFence
from bakata_c1_boot_handoff import require_runtime_unit_ready
from bakata_c1_descriptor import PreparedStore, read_outer, require_boot_clear
from bakata_c1_fenced_release import fenced_install, fenced_recover
from bakata_c1_native_backend import NativeBackend
from bakata_c1_release_callbacks import ReleaseCallbacks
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
    j.require(os.geteuid()==os.getegid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-bridge-handoff-wrong-host")
    j.require(outer.LOCK.is_file() and not outer.LOCK.is_symlink(),
              "c1-bridge-handoff-lock-unavailable")
    return outer.operations_lock()


def _session(transaction):
    j.require(j.is_id(transaction),"invalid-correlation")
    outer.require_package_clear()
    ledger=j.Journal()
    backend=NativeBackend()
    fence=AccessFence(ledger)
    j.require(outer.activation_state(outer.ACTIVATION)=="active",
              "c1-bridge-handoff-activation-pending")
    fence.verify_closed(transaction)
    prepared=PreparedStore(ledger).read(transaction)
    return ReviewedBridge(prepared=prepared,ledger=ledger,backend=backend,fence=fence)


def intent_binding(session, receipt, *, recovering):
    """Bind the same immutable maintenance review into both release routes."""
    prepared = session.prepared
    tx = prepared["transaction"]
    row = maintenance.ready_intent(session.ledger, prepared)
    j.require(row["review_sha256"] == session.review[2],
              "c1-bridge-handoff-review-drift")
    if recovering:
        j.require(maintenance.HandoffStore(session.ledger, tx).read() == row
                  and maintenance.MaintenanceJournal(session.ledger).read() is None,
                  "c1-bridge-handoff-recovery-intent-unverified")
        j.require(receipt is not None and receipt.get("c1_transaction") == tx
                  and receipt.get("migration_policy") == row["migration_policy"]
                  and receipt.get("target") == str(up.RELEASES / prepared["new_release"])
                  and receipt.get("previous") == str(up.RELEASES / prepared["old_release"])
                  and receipt.get("runtime_required") is True,
                  "c1-bridge-handoff-recovery-binding-drift")
    else:
        j.require(digest(receipt) == row["prior_outer_sha256"]
                  and (receipt is None or
                       (receipt.get("state") in ("succeeded", "rolled-back")
                        and receipt.get("c1_transaction") != tx)),
                  "c1-bridge-handoff-prior-receipt-drift")
    return row


def verify_original_boundary(session):
    """Require no inner/initial transaction or terminal archive, original pointer."""
    prepared = session.prepared
    j.require(session.ledger.read() is None
              and not os.path.lexists(session.ledger.path.parent / "initial-activation.json")
              and session.archive.read() is None
              and session.backend.current.is_symlink()
              and session.backend.current.resolve(strict=True) == up.RELEASES / prepared["old_release"],
              "c1-bridge-handoff-fresh-boundary-unverified")


def verify_fresh_boundary(session):
    """Do not clear a ready journal when another transaction is pending."""
    j.require(not os.path.lexists(outer.MARKER),
              "c1-bridge-handoff-marker-without-receipt")
    verify_original_boundary(session)


def marker_custody(marker):
    for parent in (marker.parent, *marker.parent.parents):
        info = parent.lstat()
        j.require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                  and not info.st_mode & 0o022
                  and not os.listxattr(parent, follow_symlinks=False),
                  "c1-bridge-marker-parent-unsafe")


def reconcile_orphan_marker(*, transaction, intent_sha256, migration_policy):
    """Explicit pre-receipt reconciliation, not a release or boot entrypoint.

    The reviewed caller supplies the exact original intent digest and fixed
    migration resolver. The operations lock spans verification and archival.
    Any receipt stage or evidence of release mutation blocks this route.
    """
    j.require(j.is_id(transaction) and j.is_id(intent_sha256)
              and callable(migration_policy), "c1-bridge-marker-invalid-input")
    with _host_lock():
        session = _session(transaction)
        prepared = session.prepared
        marker = outer.MARKER
        archived = marker.with_name("bridge-pre-receipt-marker-" + transaction)
        prior = read_outer(session.backend.outer_path)
        intent = intent_binding(session, prior, recovering=False)
        j.require(digest(intent) == intent_sha256, "c1-bridge-marker-intent-digest-drift")
        release = up.RELEASES / prepared["new_release"]
        journal = session.backend.outer_path
        staged = journal.with_name(journal.name + ".tmp")

        def verify():
            marker_custody(marker)
            session.fence.verify_closed(transaction)
            j.require(maintenance.HandoffStore(session.ledger, transaction).read() == intent
                      and maintenance.MaintenanceJournal(session.ledger).read() is None,
                      "c1-bridge-marker-handoff-unverified")
            j.require(read_outer(journal) == prior
                      and intent_binding(session, prior, recovering=False) == intent,
                      "c1-bridge-marker-receipt-drift")
            j.require(not os.path.lexists(staged), "c1-bridge-marker-receipt-stage-present")
            verify_original_boundary(session)
            j.require(migration_policy(release) == intent["migration_policy"],
                      "c1-bridge-marker-migration-drift")
            ReleaseCallbacks(prepared, session.ledger, session.backend).preflight()
            session.live(prepared)
            verify_original_boundary(session)
            j.require(read_outer(journal) == prior and not os.path.lexists(staged)
                      and maintenance.HandoffStore(session.ledger, transaction).read() == intent
                      and maintenance.MaintenanceJournal(session.ledger).read() is None,
                      "c1-bridge-marker-post-verification-drift")
            session.fence.verify_closed(transaction)

        def check_marker(path):
            outer.require_c1_marker(path, transaction)
            info = path.lstat()
            j.require(info.st_gid == os.getegid() and not os.listxattr(path, follow_symlinks=False),
                      "c1-bridge-marker-custody")
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        marker_custody(marker)
        pending, saved = os.path.lexists(marker), os.path.lexists(archived)
        j.require(pending != saved, "c1-bridge-marker-ambiguous-or-missing")
        identity = check_marker(marker if pending else archived)
        verify()
        j.require(os.path.lexists(marker) == pending and os.path.lexists(archived) == saved
                  and check_marker(marker if pending else archived) == identity,
                  "c1-bridge-marker-drift")
        if pending:
            # Same directory, under the operations lock. Never overwrite
            # an existing archive; both present is an ambiguous recurrence.
            os.rename(marker, archived)
        outer._sync_directory(marker.parent)
        j.require(not os.path.lexists(marker)
                  and check_marker(archived)[:4] == identity[:4],
                  "c1-bridge-marker-archive-drift")
        verify()
        require_boot_clear(ledger=session.ledger, outer_path=journal, marker=marker,
                           policy_present=True, current=session.backend.current.resolve(strict=True))
        session.fence.verify_closed(transaction)
        return {"state": "pre-receipt-marker-archived", "transaction": transaction,
                "intent_sha256": intent_sha256, "access": "closed",
                "release_performed": False, "deployment_authorized": False,
                "activation_authorized": False}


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
        prior = read_outer(session.backend.outer_path)
        intent = intent_binding(session, prior, recovering=False)
        verify_fresh_boundary(session)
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
        j.require(migration == intent["migration_policy"],
                  "c1-bridge-handoff-migration-drift")

        def verify_ready():
            verify_fresh_boundary(session)
            j.require(read_outer(session.backend.outer_path) == prior
                      and intent_binding(session, prior, recovering=False) == intent
                      and migration_policy(release) == migration,
                      "c1-bridge-handoff-pre-receipt-drift")
            session.live(prepared)

        maintenance.handoff(row=intent, ledger=session.ledger, fence=session.fence,
                            verify_ready=verify_ready)
        require_boot_clear(ledger=session.ledger,outer_path=session.backend.outer_path,
                           marker=outer.MARKER,policy_present=True,
                           current=session.backend.current.resolve(strict=True))
        verify_ready()
        def containment():
            session.static()
            j.require(maintenance.HandoffStore(session.ledger, transaction).read() == intent,
                      "c1-bridge-handoff-intent-drift")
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
        intent = intent_binding(session, receipt, recovering=True)
        release=up.RELEASES/session.prepared["new_release"]
        def containment():
            session.static()
            j.require(maintenance.HandoffStore(session.ledger, transaction).read() == intent,
                      "c1-bridge-handoff-intent-drift")
            j.require(migration_policy(release)==receipt["migration_policy"],
                      "c1-bridge-handoff-migration-drift")
        containment()
        return fenced_recover(ledger=session.ledger,backend=session.backend,
                    marker=outer.MARKER,activation=outer.ACTIVATION,
                    lock_factory=contextlib.nullcontext,verify_containment=containment,
                    smoke=smoke,cold=False,fence_factory=lambda ledger:session.fence,
                    verify_live=session.live)
