# C1 release callbacks (candidate)

Connects the exact prepared descriptor, native backend interface and persistent
swap ledger to the existing release executor's preflight, runtime_apply and
c1_finalize hooks. The outer lock is held by that executor. Target apply stages;
previous apply rolls back. Finalize reads the exact terminal outer receipt,
verifies its pointer, and delegates to the swap executor. If killed before the
inner journal exists, only an independently verified untouched original can be
accepted as a rollback; success without an inner journal is refused.

The native proof uses the actual release executor and synthetic backup fixture,
including SIGKILL before inner journal, after verification, after durable outer
success, and after inner commit. No production backend, entrypoint or activation
is enabled. The caller must persist/custody-check the prepared descriptor,
implement archive/clear and startup reconciliation before PROD use.

Terminal evidence is stored in a private per-transaction file with a canonical
outer receipt digest and exact inner record. The archive is fsynced and read
back before clearing the active journal. Retrying finalization revalidates the
live terminal runtime and never repeats destructive operations after archive.
Prepared descriptor production custody and boot integration remain separate gates.
