# Locked normal boot for C1 (candidate)

The existing systemd runtime service invokes the same boot entrypoint. The
entrypoint now acquires the shared release/backup operations lock before any
startup validation and retains it through ordered DB/WP readiness and rollback.
Shutdown also takes the lock, without imposing the startup journal gate.
ProtectSystem remains strict; only /run/lock is explicitly writable for the
existing operations lock.

The descriptor gate rejects interrupted or ambiguous C1 transactions. It does
not perform automated cold-boot recovery of a pending transaction. Until a
reviewed recovery backend supports stopped original/candidate/DB and validates
all durable identities, pending boot must fail closed. Ordinary closed-state
recovery is exercised against real Docker after restart. The unit and imports
must be installed as one reconciled host package, including the actual direct
/usr/local/lib/bakata boot entrypoint; no PROD installation in this PR.
