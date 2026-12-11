"""Fenced C1 release orchestration, deliberately not exposed by the live CLI."""
import contextlib
import datetime as dt
from pathlib import Path

import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer
from bakata_c1_access_fence import AccessFence
from bakata_c1_descriptor import PreparedStore, read_outer, require_boot_clear
from bakata_c1_release_callbacks import ReleaseCallbacks


def fenced_install(*, prepared, ledger, backend, backup, marker, activation,
                   migration_policy, lock_factory, verify_containment, smoke,
                   now=None, fence_factory=AccessFence, checkpoint=None):
    """Hold the same operations lock across fence, release and reopening.

    The reviewed caller must establish host identity and writer containment.
    Smoke must probe the private runtime directly, not the fenced listener.
    Any ambiguous failure leaves the durable access latch in place.
    """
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
    j.require(migration_policy in ("no-data-change", "backward-compatible"),
              "migration-compatibility-unverified")
    with lock_factory():
        j.require(outer.activation_state(activation) == "active",
                  "c1-requires-existing-release-activation")
        require_boot_clear(ledger=ledger, outer_path=journal, marker=marker)
        j.require(current.is_symlink() and current.resolve(strict=True) == previous,
                  "c1-fenced-install-pointer-drift")
        outer.verify_backup(backup, now)
        outer.verify_release(previous)
        outer.verify_release(release)
        fence = fence_factory(ledger)
        j.require(not fence.path.exists() and not fence.path.is_symlink(),
                  "c1-access-fence-present")
        callbacks = ReleaseCallbacks(prepared, ledger, backend, checkpoint)
        j.require(callbacks.archive.read() is None, "c1-terminal-transaction-already-archived")
        callbacks.preflight()
        verify_containment()
        PreparedStore(ledger).save(prepared)
        fence.close(tx)

        def guarded(fn, *args):
            fence.verify_closed(tx)
            verify_containment()
            return fn(*args)

        def terminal():
            receipt = read_outer(journal)
            evidence = callbacks.archive.read()
            j.require(receipt is not None and receipt.get("c1_transaction") == tx
                      and receipt.get("state") in ("succeeded", "rolled-back")
                      and evidence is not None, "c1-fenced-terminal-evidence-required")
            require_boot_clear(ledger=ledger, outer_path=journal, marker=marker)
            callbacks._archived(evidence, receipt)
            verify_containment()

        try:
            result = outer.install(
                release=release, backup=backup, current=current, journal=journal,
                marker=marker, activation=activation, now=now,
                migration_policy=migration_policy, lock_factory=contextlib.nullcontext,
                runtime_preflight=lambda: guarded(callbacks.preflight),
                runtime_apply=lambda path: guarded(callbacks.apply, path),
                smoke=lambda: guarded(smoke),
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
