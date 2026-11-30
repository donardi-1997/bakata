# MKT-05E — Reviewed marketing portfolio (offline)

The trusted service can call marketing_portfolio.report(ledger, [review_store_1, review_store_2, ...]) with one verified ICO ledger and up to ten explicitly selected, already-open review stores. Each store represents a distinct experiment in the same archive. No directory scanning, browser-supplied path, raw JSON upload, publication, HTTP route, or live platform connection is introduced.

## Contract and integrity

The report reads each latest accepted review, recalculates the existing MKT-05 projection, and checks archive, experiment, exact ledger revision/head and evaluation date against the initial verified snapshot. All review read transactions remain open until the final ledger identity check. Missing, duplicate, foreign, stale or inconsistent reviews fail the entire selection; no partial view is returned. Sort by experiment_ref for deterministic output, not as a performance ranking. A final snapshot check is not a distributed atomic transaction or a guarantee that evidence stays current after return. A ledger change may require refreshing all selected reviews before comparing again.

The minimized output includes scope and coverage, selected and ledger experiment counts, per-experiment totals, paid-attributed CPA placed/retained and retained ROAS (exact rational values or null for zero denominators), campaign and variant counts, evaluation/review provenance hashes and descriptive recommendations. Amounts are COP minor units. Order references, raw provider data, reviewer identity, private file paths and grant secrets are excluded. The output digest is an integrity reference, not authentication. Cap the serialized view at 256 KiB. Do not treat all ledger experiments as mature or reviewed.

The ICO ledger checks duplicate reviewed orders in a shared store/token namespace, but cross-experiment ad spend and fixed-cost allocations do not yet have a verified common source identity or coverage proof. Therefore portfolio_totals is explicitly null, with a blocked reason. Do not sum orders, revenue, spend, conversions, contribution or ROAS across rows in the UI. Even distinct reviewed experiments cannot prove causal or comparable returns; no winner, spending or execution authority. A separate aggregation contract must establish cost uniqueness, coverage and comparable cohorts before enabling totals.

## Next gates

Six regression tests, including two actual local stores tied to two settled experiments, cover deterministic selection, zero denominators, privacy, duplicates, missing/stale evidence, concurrent ledger change and foreign scope. CI pending. Future work: bounded configured store discovery, viewer authorization, private atomic multi-experiment publication with a PHP contract and comparison screen, freshness and rollback; retain existing single-experiment publisher until validated. No AWS or advertising changes. No credentials or production access.

The MKT-05E PR is cumulative against main because the current CI pull_request trigger is restricted to main. It includes MKT-05B/C/D changes from #109/#111/#112 for combined validation; do not merge duplicate branches independently without reconciling the dependency chain.
