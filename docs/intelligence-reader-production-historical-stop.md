# Production historical stop continuity

PR #285 merged 7ee06155a0b4919ee9e7ad54527c974f69ca0ebf.
SSM 9d8e1e40-6348-4182-ba4d-bdd6a3672860 verified 28 exact Git
dependency blobs and PRODUCTION_BOOT_MIGRATION_PREFLIGHT_PASS.
Daemon PID 758, invocation c78d03a5e164465e9cad560315d06eee unchanged;
commercial containers healthy, no research resources, old service
sha256 d816bcc94685d0575aec75a6b5371b8f7d625083fd705ee753fea0850a6222df.

SSM 9f3acf19-6dba-42dd-a9fa-55b44866e048 confirmed three complete
stop tables. Two extra historical tables have durable exact intents;
the primary guarded service only restores the current run. Retain
both historical intents and tables. The two pinned entries are
specific to this production host; no generic discovery or removal.
Other audit intents with no current kernel table are not activated.
The new module verifies both in every verify-only path (migration
preflight `reconcile` and census `production_admission()`); an absent
or partial pair fails closed there. Only the restore entry point used
at boot (`production(restore=True)`) tolerates both intents being
absent before window B6 places them, returning the explicit
`historical-stop-not-provisioned` state and touching no firewall
state. It is included in the deterministic release. A real
nftables CI rehearsal checks digest refusal before any mutation,
restoration from absence, verification and idempotence.

For a separately reviewed production install, add a root-owned
drop-in on bakata-guarded-boot-stop.service with
ExecStartPost=/usr/bin/python3 -m intelligence.research_live_historical_stop
using the same versioned PYTHONPATH as the primary unit. This orders
historical restoration after the primary stop and before Docker,
and fails Docker admission on uncertain historical state. Do not
install the drop-in yet: validate the real systemd graph and rollback
with it, review the commercial availability tradeoff, and ensure
the production installer pins old unit and manifest hashes, holds
creator locks, independently verifies disabled reader identity,
and preserves all three tables and evidence on any rollback.
The prior EC2 reboot test did not exercise this new historical
module/drop-in. No host installation, service restart, identity
activation, or supplier calls were performed by this change.
