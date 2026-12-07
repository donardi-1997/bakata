# P1 operations (initial read-only increment)

Depends on P0. The portal reads only two exact evidence keys in the existing private versioned storage bucket; no direct SSM, backup-bucket read, Cost Explorer or GitHub credential permission is added to the Lambda. No new infrastructure, backup execution, restore or deployment is enabled by this increment.

## Operator collection

From the validated checkout, with the existing AWS profile:

```powershell
py -3 infra/ops-control/collect_p1.py --profile bakata
py -3 infra/ops-control/collect_p1.py --profile bakata --costs --publish
```

The first command performs read-only backup inventory; the second explicitly permits a Cost Explorer query and publishes one checksummed encrypted version of the fixed P1 JSON object. Running without --costs produces no cost data; do not publish that mode if retaining a cost snapshot is required. Cost Explorer API requests may be billed; automate only with an approved budget and low-frequency collection. The initial scope is account-wide unblended cost from UTC month start through the previous UTC day (end exclusive); not a Bakatá-only allocation or a final invoice. Estimated totals and negative adjustments are supported, and unknown services are grouped as other. Never convert absent costs to zero.

## Backups

The historical production backup path is still the legacy dev/ prefix. Enumerate only the known naming scheme and count observed groups; inspect the latest group for the six expected nonempty files. This is inventory completeness, not checksum verification, recovery-point consistency, or independent restore. The host config archive can contain secrets: never download it through the portal. Implement a separate isolated restore acceptance before certifying restorability; no automatic create/delete/restore operation is offered.

## Deployment control

An optional --manifest path accepts an existing immutable BPR promotion manifest through the repository's structural validator. Even a valid manifest results only in review-required, never GO or execution approval. Verify provenance, actual immutable artifact bytes, target identity, independent backup restoration, rollback, smoke tests and owner approval through the existing BPR workflow. The portal links to Actions and does not dispatch a workflow, invoke SSM, apply production changes or bypass the release latch. Actual controlled execution is a later P1 increment with separately scoped roles and explicit approval.

## Activation

Merge and accept P0 first, then reconcile this stacked branch to main and run exact-head CI. Publish and deploy the reviewed portal release using the existing versioned artifact/change-set procedure; preserve the custom domain certificate parameter. P1 evidence is separate from P0 and expires as current evidence after one hour; the UI never treats missing/stale evidence as permission to deploy. The current operator collector is on-demand only; schedule and verify unattended collection separately, with costs queried no more frequently than the approved cadence.
