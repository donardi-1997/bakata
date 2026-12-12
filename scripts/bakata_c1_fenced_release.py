"""Fenced C1 release orchestration, deliberately not exposed by the live CLI."""
import contextlib
import datetime as dt
from pathlib import Path

import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer
from bakata_c1_access_fence import AccessFence
from bakata_c1_descriptor import PreparedStore, read_outer, require_boot_clear
from bakata_c1_release_callbacks import ReleaseCallbacks
from bakata_c1_stopped_recovery import recover_pending
from bakata_c1_terminal_archive import digest


def fenced_install(*, prepared, ledger, backend, backup, marker, activation,
                   migration_policy, lock_factory, verify_containment, smoke,
                   now=None, fence_factory=AccessFence, checkpoint=None, verify_live=None,
                   preclosed=False):
    """Hold the same operations lock across fence, release and reopening.

    The reviewed caller must establish host identity and writer containment.
    Smoke must probe the private runtime directly, not the fenced listener.
    Any ambiguous failure leaves the durable access latch in place.
    verify_live(record) is a distinct running-runtime check. None is retained
    only for earlier isolated coordinator callers; the reviewed release entry
    supplies it. It is never invoked on a stopped intermediate topology.
    """
    # The first-release maintenance path may hand off an already closed
    # fence. It must retain the exact durable descriptor and a real live
    # verifier. Ordinary release entrypoints never request this option.
    j.require(type(preclosed) is bool and (not preclosed or callable(verify_live)),
              "c1-preclosed-live-verifier-required")
    prepared = j.validate(prepared)
    tx = prepared["transaction"]
    current, journal = backend.current, backend.outer_path
    marker, activation = Path(marker), Path(activation)
    release = j.up.RELEASES / prepared["new_release"]
    previous = j.up.RELEASES / prepared["old_release"]
    now = now or dt.datetime.now(dt.timezone.utc)
    j.require(prepared["phase"] == "prepared" and callable(verify_containment)
              and callable(smoke) and callable(lock_factory),
              "c1-fenced-install-invalid-contract")
    j.require(verify_live is None or callable(verify_live), "c1-live-verifier-invalid")
    j.require(migration_policy in ("no-data-change", "backward-compatible"),
              "migration-compatibility-unverified")
    with lock_factory():
        outer.require_package_clear_for(current=current, journal=journal, marker=marker)
        j.require(outer.activation_state(activation) == "active",
                  "c1-requires-existing-release-activation")
        require_boot_clear(ledger=ledger, outer_path=journal, marker=marker)
        j.require(current.is_symlink() and current.resolve(strict=True) == previous,
                  "c1-fenced-install-pointer-drift")
        outer.verify_backup(backup, now)
        outer.verify_release(previous)
        outer.verify_release(release)
        fence = fence_factory(ledger)
        store = PreparedStore(ledger)
        if preclosed:
            j.require(store.read(tx) == prepared, "c1-preclosed-descriptor-drift")
            fence.verify_closed(tx)
            prior = read_outer(journal)
            j.require(prior is None or prior.get("c1_transaction") != tx,
                      "c1-preclosed-transaction-already-used")
        else:
            j.require(not fence.path.exists() and not fence.path.is_symlink(),
                      "c1-access-fence-present")
        callbacks = ReleaseCallbacks(prepared, ledger, backend, checkpoint)
        j.require(callbacks.archive.read() is None, "c1-terminal-transaction-already-archived")
        callbacks.preflight()
        verify_containment()
        if preclosed:
            fence.verify_closed(tx)
        else:
            store.save(prepared)
            fence.close(tx)
        if verify_live is not None:
            fence.verify_closed(tx)
            verify_containment()
            verify_live(prepared)

        def guarded(fn, *args):
            fence.verify_closed(tx)
            verify_containment()
            return fn(*args)

        def verified_smoke():
            smoke()
            if verify_live is not None:
                verify_live(callbacks._record() or prepared)

        def terminal():
            receipt = read_outer(journal)
            evidence = callbacks.archive.read()
            j.require(receipt is not None and receipt.get("c1_transaction") == tx
                      and receipt.get("state") in ("succeeded", "rolled-back")
                      and evidence is not None, "c1-fenced-terminal-evidence-required")
            require_boot_clear(ledger=ledger, outer_path=journal, marker=marker)
            callbacks._archived(evidence, receipt)
            verify_containment()
            if verify_live is not None:
                verify_live(evidence["record"] or prepared)

        try:
            result = outer.install(
                release=release, backup=backup, current=current, journal=journal,
                marker=marker, activation=activation, now=now,
                migration_policy=migration_policy, lock_factory=contextlib.nullcontext,
                runtime_preflight=lambda: guarded(callbacks.preflight),
                runtime_apply=lambda path: guarded(callbacks.apply, path),
                smoke=lambda: guarded(verified_smoke),
                c1_transaction=tx,
                c1_finalize=lambda receipt: guarded(callbacks.finalize, receipt))
        except ValueError as exc:
            # A verified rollback is terminal, but an arbitrary failure is not.
            # Never reopen on a stale receipt, incomplete archive or marker.
            if str(exc) == "smoke-failed-rolled-back":
                fence.reopen(tx, validate_terminal=terminal)
            raise
        j.require(result["state"] == "succeeded", "c1-fenced-install-not-terminal")
        fence.reopen(tx, validate_terminal=terminal)
        return result


def fenced_recover(*, ledger, backend, marker, activation, lock_factory,
                   verify_containment, smoke, cold, fence_factory=AccessFence,
                   defer_reopen=False, verify_live=None):
    """Resume a transaction-bound fence without replaying a confirmed release.

    This opt-in coordinator is not a systemd entrypoint. The caller must
    establish whether the runtime is stopped or live, and must arrange unit
    ordering such that reopening the socket cannot reacquire this lock.
    A latch without its matching outer receipt is manual reconciliation.
    """
    marker = Path(marker)
    current, journal = backend.current, backend.outer_path
    j.require(type(cold) is bool and type(defer_reopen) is bool and callable(verify_containment)
              and callable(smoke) and callable(lock_factory),
              "c1-fenced-recovery-invalid-contract")
    j.require(not defer_reopen or cold, "c1-fenced-defer-requires-cold")
    j.require(verify_live is None or callable(verify_live), "c1-live-verifier-invalid")
    with lock_factory():
        outer.require_package_clear_for(current=current, journal=journal, marker=marker)
        ledger.custody()
        j.require(outer.activation_state(activation) == "active",
                  "c1-requires-existing-release-activation")
        receipt = read_outer(journal)
        j.require(receipt is not None and j.is_id(receipt.get("c1_transaction")),
                  "c1-fenced-recovery-receipt-unbound")
        tx = receipt["c1_transaction"]
        fence = fence_factory(ledger)
        j.require(fence.bound(tx), "c1-fenced-recovery-latch-missing")
        prepared = PreparedStore(ledger).read(tx)
        callbacks = ReleaseCallbacks(prepared, ledger, backend)
        row = callbacks._record()
        evidence = callbacks.archive.read()
        if evidence is not None:
            j.require((row is None or row == evidence["record"])
                      and evidence["outer_sha256"] == digest(receipt),
                      "c1-fenced-recovery-archive-drift")
        record = (evidence["record"] if evidence is not None else row) or prepared
        data = backend.inventory(record)
        j.require(data["outer"] == receipt and current.is_symlink()
                  and current.resolve(strict=True) == j.up.RELEASES / data["pointer_release"],
                  "c1-fenced-recovery-pointer-drift")
        decision = j.outer_decision(record, receipt, data["pointer_release"])
        j.require(decision in ("commit", "rollback")
                  and j.recovery_plan(record, **data)["state"] != "reconciliation-required",
                  "c1-fenced-recovery-ambiguous")
        for key in ("old_release", "new_release"):
            outer.verify_release(j.up.RELEASES / prepared[key])
        pending = marker.exists() or marker.is_symlink()
        if pending:
            outer.require_c1_marker(marker, tx)
        else:
            # No marker is legal only for a fully archived, cleared release.
            require_boot_clear(ledger=ledger, outer_path=journal, marker=marker,
                               policy_present=True, current=current.resolve(strict=True))
            j.require(row is None and evidence is not None
                      and receipt["state"] in ("succeeded", "rolled-back")
                      and data["slots"] == {"canonical": evidence["wordpress_id"],
                                            "previous": None, "next": None}
                      and data["policy"]["wordpress_id"] == evidence["wordpress_id"],
                      "c1-fenced-recovery-terminal-unverified")
        if defer_reopen:
            # During the runtime oneshot, do not synchronously enqueue jobs
            # on units that may themselves depend on the runtime oneshot.
            fence.verify_closed(tx)
        else:
            fence.close(tx)

        def guarded(fn, *args):
            fence.verify_closed(tx)
            verify_containment()
            return fn(*args)

        def verified_smoke():
            smoke()
            if verify_live is not None:
                archived = callbacks.archive.read()
                verify_live((archived["record"] if archived else callbacks._record()) or prepared)

        guarded(lambda: None)
        if pending:
            if cold:
                result = recover_pending(
                    ledger=ledger, outer_path=journal, marker=marker, current=current,
                    lock_factory=contextlib.nullcontext,
                    backend_factory=lambda prepared: backend,
                    smoke=lambda: guarded(verified_smoke))
            else:
                result = outer.recover(
                    current=current, journal=journal, marker=marker,
                    lock_factory=contextlib.nullcontext,
                    runtime_preflight=lambda: guarded(callbacks.preflight),
                    runtime_apply=lambda path: guarded(callbacks.apply, path),
                    c1_finalize=lambda final: guarded(callbacks.finalize, final),
                    smoke=lambda: guarded(verified_smoke))
        else:
            # Crash after archive/marker cleanup, before public access opens.
            # Never recreate the release or roll back a durable outer commit.
            if cold:
                guarded(backend.prepare_recovery, record, prepared["database_id"],
                        evidence["wordpress_id"])
            result = {"state":receipt["state"], "commercial_recovery_verified":False}

        expected = "succeeded" if decision == "commit" else "rolled-back"
        j.require(result["state"] == expected, "c1-fenced-recovery-not-terminal")

        def terminal():
            final = read_outer(journal)
            archived = callbacks.archive.read()
            j.require(final is not None and final.get("c1_transaction") == tx
                      and final["state"] == expected and archived is not None,
                      "c1-fenced-recovery-terminal-drift")
            require_boot_clear(ledger=ledger, outer_path=journal, marker=marker,
                               policy_present=True, current=current.resolve(strict=True))
            callbacks._archived(archived, final)
            verify_containment()
            smoke()
            if verify_live is not None:
                verify_live(archived["record"] or prepared)

        if defer_reopen:
            # Runtime boot must return before a synchronous socket start.
            # Preserve durable latch across the boundary; no lock handoff
            # token or in-memory success can authorize a subsequent open.
            guarded(terminal)
            return dict(result, access="closed")
        fence.reopen(tx, validate_terminal=terminal)
        return dict(result, access="open")
