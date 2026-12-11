# C1 outer release finalization contract (draft)

Native WordPress/MariaDB proof #576 run 48695423214 passed with synthetic
data and fixture-controlled outer receipts. This block extends the real release
executor with an optional transaction-bound terminal callback, under its
existing lock. The terminal outer receipt is written first. Retain installation
marker until exact matching finalization evidence succeeds. On a confirmed
release, do not roll back the pointer merely because retirement fails.
Recovery requires the same callback and preserves the terminal decision.
No new release activation may be performed during a C1 transaction.

The callback is intentionally not connected to the production CLI. It must
validate the durable C1 journal and full runtime before retiring any old
container, archive evidence idempotently and handle interruption before inner
journal creation. Existing active-C1 gate stays in place. No host changes.
Tests exercise actual release pointer, lock and journals with fixture callbacks;
native combined release-executor rehearsal remains required.
