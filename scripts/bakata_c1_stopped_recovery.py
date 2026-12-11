"""Pending C1 boot recovery coordinator, opt-in candidate only.

The reviewed backend must validate stopped DB/WP and gateway profiles before
mutation, start only exact pinned IDs, verify database readiness and fence
external application access. Never use this as a live entrypoint until the
host backend and marker transaction binding are independently reviewed.
"""
import contextlib
import os
from pathlib import Path
import stat

import bakata_c1_swap_journal as j
from bakata_c1_descriptor import PreparedStore, read_outer, require_boot_clear
from bakata_c1_release_callbacks import ReleaseCallbacks
from bakata_prod_release_executor import recover, verify_release


def recover_pending(*, ledger, outer_path, marker, current, lock_factory,
                    backend_factory, smoke):
    """Reconcile a known stopped transaction under one exclusive lock.

    backend_factory(prepared) supplies a backend with inventory, normal swap
    methods and prepare_recovery(record, database_id, start_wordpress_id).
    The latter must verify DB image/volume/network and all selected stopped
    endpoints before starting anything. A None WP ID means start DB only;
    rollback will restore and start the previous runtime itself.
    """
    marker, current, outer_path = Path(marker), Path(current), Path(outer_path)
    with lock_factory():
        ledger.custody()
        info = marker.lstat()
        j.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                  and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                  "c1-boot-marker-unsafe")
        receipt = read_outer(outer_path)
        j.require(receipt is not None and j.is_id(receipt.get("c1_transaction")),
                  "c1-boot-transaction-unbound")
        prepared = PreparedStore(ledger).read(receipt["c1_transaction"])
        callbacks = ReleaseCallbacks(prepared, ledger, backend_factory(prepared))
        row = callbacks._record()
        evidence = callbacks.archive.read()
        if evidence is not None:
            j.require(row is None or row == evidence["record"],
                      "c1-terminal-active-journal-drift")
            row = evidence["record"]
        record = row or prepared
        data = callbacks.backend.inventory(record)
        j.require(data["outer"] == receipt and current.is_symlink()
                  and current.resolve(strict=True) == j.up.RELEASES / data["pointer_release"],
                  "c1-boot-outer-pointer-drift")
        decision = j.outer_decision(record, receipt, data["pointer_release"])
        plan = j.recovery_plan(record, **data)
        j.require(decision in ("commit", "rollback") and
                  plan["state"] != "reconciliation-required",
                  "c1-boot-recovery-ambiguous")
        if evidence is not None:
            from bakata_c1_terminal_archive import digest
            j.require(evidence["outer_sha256"] == digest(receipt) and
                      receipt["state"] in ("succeeded", "rolled-back"),
                      "c1-boot-archive-receipt-drift")
        # Both immutable releases must be valid before any startup or mutation.
        verify_release(j.up.RELEASES / prepared["old_release"])
        verify_release(j.up.RELEASES / prepared["new_release"])
        old_id = prepared["old_policy"]["wordpress_id"]
        if decision == "commit":
            selected = record["candidate_id"]
        elif row is None or evidence is not None:
            # A no-swap or already archived rollback needs the original alive
            # for preflight; it must be the only canonical container.
            j.require(data["slots"] == {"canonical": old_id, "previous": None, "next": None}
                      and data["policy"] == prepared["old_policy"],
                      "c1-boot-original-not-untouched")
            selected = old_id
        else:
            selected = None
        if selected is not None:
            j.require(data["slots"]["canonical"] == selected,
                      "c1-boot-selected-identity-drift")
        callbacks.backend.prepare_recovery(record, prepared["database_id"], selected)
        # The actual outer lock is held by this function through recovery and
        # eligibility checks. Do not acquire the non-reentrant flock twice.
        result = recover(current=current, journal=outer_path, marker=marker,
                         lock_factory=contextlib.nullcontext, smoke=smoke,
                         runtime_apply=callbacks.apply, runtime_preflight=callbacks.preflight,
                         c1_finalize=callbacks.finalize)
        j.require(result["state"] == ("succeeded" if decision == "commit" else "rolled-back"),
                  "c1-boot-recovery-not-terminal")
        require_boot_clear(ledger=ledger, outer_path=outer_path, marker=marker,
                           policy_present=True, current=current.resolve(strict=True))
        return result
