# MKT-03 — Reviewed advertising/sales reconciliation

Python API: intelligence.marketing_reconciliation.report(ledger, metrics_batch, attribution).
Supply an existing ExperimentLedger instance in the trusted local administrative process. The function uses the ledger's verified snapshot and MKT-02 recomputation; it never appends a ledger event, adjusts budgets, contacts WooCommerce, or stores traffic. The existing ledger connection is read-write capable; this function only reads. No CLI or production activation.

## Prerequisites

ICO-04 must already have reconciled the experiment with a complete reviewed, mature Woo sales cohort. Manually reconciled aggregates are insufficient. The frozen experiment product and ID must match the manifest. At registration set baseline.attribution_ref to the exact MKT-01 manifest SHA-256. At ICO-04 settlement set review.advertising_ref to the exact recomputed MKT-02 metrics SHA-256; spend in centavos must match exactly. These refs fit the existing opaque reference contract. Metrics review must be no later than settlement. Manifest and metrics must cover the entire experiment with UTC midnight boundaries, matching the ledger's half-open day range. Historical registrations with arbitrary attribution references are not silently migrated. No automatic registration or settlement.

## Reviewed assignment contract

Exact fields: version=marketing-reconciliation-v1, archive_ref, ledger_revision, ledger_head_sha256, manifest_sha256, metrics_sha256, sales_sha256, review_ref, coverage_ref, complete=true, rows.

Use the current verified ledger revision/head, exact reconciled sales digest, manifest/metrics digests, and opaque references to the review and cohort coverage. Every pseudonymous ICO-04 order reference must appear exactly once (max 40); no unknown or duplicate orders, no duplicated evidence refs. Empty orders are valid when the settled cohort is empty. Rows have exactly order_ref, classification, evidence_ref, campaign_ref, variant_ref, click_utc, placed_utc.

classification=paid requires existing campaign/variant and reviewed exact UTC click and order-placement timestamps. Click must occur in the experiment, before or at order placement, inside the declared lookback; placement must occur within the experiment and match the Woo snapshot's UTC date. The Woo snapshot contains only a day, not a verified click or timestamp. The reviewer asserts these and the last-paid-click rule from independently reviewed evidence; software does not prove last-click precedence or consent. Other classifications are organic, ambiguous, unattributed, and all four campaign/variant/time fields must be null. Cross-channel/competing claims that cannot be resolved belong in ambiguous; do not infer paid conversions from platform counts.

Keep input references and pseudonyms private; no raw buyer ID, click ID, cookies, URL or PII. No traffic collection, tracking pixel or consent implementation. A production first-party attribution design, explicit privacy/retention/consent review and external evidence acquisition remain pending.

## Projection and limits

Every variant appears, including those without sales. Nonpaid/uncertain cohorts stay separate. Count placed, retained, failed/cancelled and returned orders, and aggregate retained revenue, costs and losses from the reviewed ledger settlement. Verify all grouped sums against actual. Ad spend remains allocated according to MKT-02; fixed test cost remains unallocated by variant, but included once in total realized contribution. No fractional order assignment, partial refunds, unresolved orders or larger cohort than ICO-04 supports. No cross-experiment deduplication beyond the existing ledger's verified history; no independent registry or persisted attribution revision. Do not combine projections from competing reviews, different archives or multiple manifests as unique orders. Current revision required when generating a projection, even after unrelated changes. Review assertions and hashes do not authenticate source or causality.

Output contains aggregates, scope/digests and flags, not order tokens, timestamps or settlement refs. The attribution digest sorts rows by order ref, deterministic for equivalent assignments. No authority flags become true. Platform-reported conversions are never used to count orders. A paid classification alone is not evidence that an ad caused a sale. Retained sales in this contract are reviewed paid/settled after maturity, not all orders physically delivered before returns.

## Verification

Six new integration test methods use an actual temporary ExperimentLedger, registration, mature settlement, and the existing MKT-02 fixture. Tests cover totals, privacy, replay, stale scope, mismatched digests/spend, duplicate/unknown/missing assignments, bad click times, zero-order loss and fake ledger rejection. Tests were committed before implementation; full integration execution requires GitHub CI because the local sandbox cannot clone the repository (DNS). No claim of passing new tests until hosted results. Prior MKT-02 Foundation checks passed (46341313867).

Next: MKT-04 evaluation of reviewed cohorts, exact CPA/ROAS and contribution, evidence/maturity limits; no autonomous decisions.
