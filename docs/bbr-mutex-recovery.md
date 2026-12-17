# BAB mutex recovery and migration

Status: proposed; independent review and operational authorization required. No live bus changes are authorized by this document.

## Migration

1. Inventory every Windows, WSL, scheduled and interactive BAB writer and its executable revision. Identify the canonical shared root and authorized operator.
2. Stop and disable all writer launch paths under separate operator authorization. Confirm no active writers or pending launches on either platform. If quiescence cannot be established, stop.
3. Preserve a restricted backup of the bus, registry, receipts, intents and pending records. Record hashes and inventory without exporting message content.
4. Inspect legacy lock files and directory mutexes. A lock file is not evidence of an active owner; a directory mutex is not evidence of an abandoned owner. Never infer abandonment from age.
5. Resolve pending imports and exports using their custody records. Ambiguous remote publication requires reconciliation, not another POST.
6. Switch every writer to the same reviewed revision while quiescent. Mixed legacy file locks and directory mutexes are unsupported. Verify permissions and shared root identity. Run isolated synthetic checks before reopening writers.
7. Resume only explicitly authorized writers. Record revisions, checks and operator approval. Rollback requires the same quiescence and custody review; do not restore an older snapshot over newer messages.

## Abandoned directory mutex

- Timeout is fail-closed. Do not steal, rename or automatically remove a mutex.
- Identify the exact guard and canonical parent; reject links/reparse points and unexpected contents.
- Establish all-writer quiescence, including Windows and WSL. Prove the prior owner cannot resume; if ownership is unknown, require complete verified quiescence.
- Inspect pending records, message UUID uniqueness, export intents and receipts. Preserve evidence before any change.
- Obtain explicit operator approval for the exact empty guard. Remove only that directory using a nonrecursive removal operation; never delete the parent or unrelated guards.
- If removal fails, guard is nonempty, identity changes, or evidence conflicts, stop. Do not force removal.
- Validate custody and run a synthetic acquisition/release check before authorized resumption.

## Limits

The directory mutex is cooperative, not a security boundary against hostile local writers. Restrictive ACLs and trusted writers remain mandatory. Bounded ENOENT retries do not prove DrvFS root cause. No live migration, recovery, GitHub transport activation, or production change is implied. Stress validation and independent review remain required.
