# ICO-01 — Persistent experiment registry

Separate single-host SQLite database, version 1, application_id 0x424B4531. Independent of commercial archive, calibration, research and WordPress. Local trusted Python API only; no service, credentials, external network, real orders, budget reservation or execution. All operations use opaque refs and aggregate amounts in IC-01/IC-05 COP centavos. Never use actor refs as authenticated identities.

## Usage

From services/intelligence, on a private local filesystem in an operator-owned 0700 directory (not Git or a shared/network filesystem):

```python
from intelligence.experiment_ledger import ExperimentLedger

ledger = ExperimentLedger.initialize("/private/experiments.sqlite",
    archive_ref="bakata-experiments", maturity_days=14)
# For subsequent sessions: ExperimentLedger(path, archive_ref="bakata-experiments")
# Explicit maturity policy is fixed per ledger; 14 is an example, not approved policy.
snapshot = ledger.snapshot()
# Supply a complete reviewed IC-01 campaign input, explicit future dates and canonical refs:
# ledger.register(snapshot["revision"], actor_ref="operator-ref",
#     experiment_ref="experiment-1", product_ref="product-1",
#     attribution_ref="attribution-1", starts_on="YYYY-MM-DD", ends_on="YYYY-MM-DD",
#     campaign=campaign)
# After window end plus maturity, reconcile all terminal orders and costs:
# ledger.reconcile(current_revision, actor_ref="reviewer-ref",
#     experiment_ref="experiment-1", expected_baseline_sha256=frozen_digest,
#     actual=actual_without_recorded_on)
# ledger.learning_input("product-1", policy_ref="review-policy", min_completed=2)
ledger.close()
```

Creates an exclusive 0600 file; never overwrites or recreates existing or missing ledger on open. If initialization fails, preserve file for investigation. Database identity, exact schema and immutable scope are verified on read. Maturity days 1–90 fixed once. Default UTC host clock assigns frozen_on and recorded_on, no caller date override in registration or reconciliation; clock injection is a trusted testing seam, not remote API. Dates follow IC-05 (exclusive end, start strictly after registration date, max 90-day window). Revalidate the full IC-01 campaign and require both scenarios review-ready; registration does not authorize a launch. No overlapping windows for same declared product; attribution refs globally unique. Reconciliation requires existing open baseline digest and complete mature actuals under IC-05, only once, globally unique actual evidence reference. No silent replacement or deletion. Every event records actor, UTC instant, scope, revision, payload and prior SHA-256; the digest binds canonical bytes. Reads check chain continuity, chronological order, scope and replay business rules. SQL triggers block updates/deletes/replacements via normal connection. Not cryptographic authentication or tamper-proof storage: a privileged local writer can rewrite schema or chain, change the host clock or truncate history. External trusted anchoring/identity verification is future work.

Writers serialize under BEGIN IMMEDIATE, require expected global revision and roll back on invalid input; two operators with stale snapshot cannot both append. On conflict reread and explicitly re-evaluate. On unknown commit outcome reread and reconcile before retrying; no automatic replay, no automatic side effects. Snapshot returns full bounded event history; protect its contents. learning_input includes all registered experiments for exact product, including missing outcomes, then revalidates IC-05 input; rejects empty or >100 records rather than truncating. No period selection or correction workflow yet; preserve originals and investigate incorrect entries, do not reset ledger. Product/attribution/evidence refs do not prove source uniqueness or underlying order nonoverlap. No proof of actual campaign launch or complete acquisition of experiments.

Capacity: 2000 events, 32 KiB per canonical event, 96 MiB main SQLite pages per connection, not a quota on journal/backups/temp. Full bounded replay on each transaction; intended for modest local pilot, not high-throughput or distributed use. Use private directory, protected backups and volume encryption; no PII, secrets or raw order records. Check integrity and replay after SQLite Backup API restore into new private path before resuming. No retention deletion or automatic recovery. Test suite covers reopen, immutable records, stale writers, overlap, maturity, hash mismatch, duplicate attribution/evidence, clock rollback and complete missing-outcome export. Next ICO-02 must provide budget reservations, not treat this registry as spend approval.
