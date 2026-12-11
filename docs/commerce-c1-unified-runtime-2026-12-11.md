# C1 runtime integration candidate — 2026-12-11

This is an isolated review candidate, not a release or installation authorization.

## Reconciliation
- First parent a23d9440c1b415dbf07184a2ccedfff4cc80b025 (#630), Full BCI 48862394014 PASS; PR Foundation 48862351852 attempt 2 PASS; four additional scoped workflows PASS.
- Second parent ccb0172babd876b0886d4b4c625c97f635b5e15a (#623, includes #586). Common ancestor 37fdbe8295f564bae7c7ee8630f2d1452b44eed9.
- Merge 5bb499720b3b5a6ddb1c4b7586c031258e98967a: exhaustive three-way comparison of regular tree entries (1879 ancestor, 1993 first parent, 1941 second parent); 79 independent runtime changes, one conflict, no deletions relative to first parent. Verified 2055 resulting paths against expected union. Conflict limited to bootstrap insertion in bakata-core.php: preserve C1SchedulerContainment registration before CatalogProxy registration, all first-parent content otherwise unchanged.
- Both source branches and their prior receipts remain intact. Do not merge competing PRs or interpret past exact-SHA evidence as proof of this combined head.

## Remaining acceptance
1. Full BCI on exact combined head, including both catalog scale and runtime/boot contracts.
2. Audit coherent host package and actual unit/entrypoint routing. Verify independent writer containment, installed package custody, gateway identity and native integrated boot and recovery. Pending recovery must remain fail-closed; do not bypass checks.
3. Repeat native evidence against the combined exact candidate. Prior isolated restoration and gateway tests establish only their original scoped evidence.
4. Review release and installation scope before separate production authorization. No provider traffic, access policy changes, scheduler activation or deployment performed here.
5. #627 remains reserved: historical page 607 outcome unknown; checkpoint must remain preserved until separately evidenced and authorized recovery.

