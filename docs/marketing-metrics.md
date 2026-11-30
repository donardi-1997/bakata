# MKT-02 — Offline advertising metrics

Use from services/intelligence:

    python -m intelligence.marketing_metrics < /private/metrics.json

Python API: intelligence.marketing_metrics.report(data). No SDK, database, filesystem writes, tracking, ad actions or network.

## Contract

Required batch fields: version=marketing-metrics-v1, manifest (the MKT-01 input), manifest_sha256 (the exact MKT-01 digest), platform, attribution (same model and integer window_days as manifest), currency=COP, review_ref, source_ref, reviewed_at_utc, start_utc, end_utc, rows.

Each row contains campaign_ref, variant_ref, evidence_ref (unique in batch), start_utc, end_utc, impressions, link_clicks, spend_minor, reported_conversions. Use integers 0 through 10^12 for numeric inputs; reported_conversions alone permits null (explicit unknown, not zero). Monetary units are COP centavos, not pesos. No currency conversion. Use only link-click metrics with consistent definitions; no automatic normalization of provider-specific click or conversion semantics. No assumption that clicks cannot exceed impressions. Source and review refs are opaque local assertions, not authenticated evidence; do not put personal data in them.

The requested nonempty UTC half-open period must fit inside the manifest and end no later than declared review time. Every manifest variant must have a complete, contiguous partition of that period. Adjacent intervals accepted, gaps, overlaps, repeated evidence refs, unknown variants and missing rows rejected. Represent reviewed zero traffic explicitly, never synthesize zero rows. Single-platform batch only, no cross-platform totals. Up to 2,000 rows, 1 MiB input. The engine verifies declared temporal coverage, not completeness of an external export or truth of review time. Closed reporting period is not conversion maturity.

The output contains product, experiment, platform, attribution and source refs, period, coverage='declared-complete', per-variant metrics, totals and a canonical SHA-256 of the entire normalized batch including manifest. Rows sort by campaign/variant and start, so replay of same input with reordered rows yields same report. Other manifest list order remains significant. Keep original inputs privately for verification. No persistent importer, global deduplication, replacement/correction protocol or ledger write yet: do not add reports from overlapping periods or sum different revisions of the same report. Later stages must verify the exact digest and enforce persistent uniqueness.

## Exact metrics

CTR = link_clicks / impressions (fraction, multiply by 100 for percentage); CPC = spend_minor / link_clicks; CPM = 1000 * spend_minor / impressions. Each returned ratio has exact integer numerator/denominator, or null for zero denominator. Compute pooled ratios from sums, not mean of variant ratios. If any row has unknown reported conversions, the corresponding aggregate is null. Reported conversions can double count distinct provider events or represent later changes; never treat them as unique orders, retained sales, or attribution causality. Source authenticated, sales verified, spending authorized, campaign activated and Woo mutation flags are always false.

Synthetic example: three variants each with 1,000 impressions, 50 link clicks, 200,000 COP centavos spent and 2 reported conversions. Total: 3,000 impressions, 150 clicks, COP 6,000 spend, CTR 5%, CPC COP 40, CPM COP 2,000, 6 reported conversions. No orders or revenue inferred.

## Verification

Seven new unit test methods and six previous MKT-01 tests passed in an isolated local Python copy (13 total). New tests first failed on missing module import; full suite for the repository not run locally. Git blob hashes matched local tested source and tests after upload. Foundation CI automatically discovers the tests. MKT-01 cumulative CI had already passed (46339880861). New cumulative CI pending.

Next: MKT-03 reviewed attribution/cohort reconciliation with WooCommerce/ICO-04, without collecting real traffic or writing to production before consent and authorization review.
