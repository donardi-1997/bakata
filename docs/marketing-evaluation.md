# MKT-04 — Descriptive advertising evaluation

Python API: intelligence.marketing_evaluation.report(ledger, metrics_batch, attribution, policy). Recomputes MKT-03 against the actual verified ICO ledger; reads again and requires the same archive, revision and head. Reuses IC-05's frozen baseline/mature settlement review and IC-01's frozen stress target CPA. Checks exact agreement of IC-05 net contribution and MKT-03 totals. No writes, network, provider calls or credentials.

## Reviewed policy

Required keys: policy_ref (opaque reference); min_paid_orders (1–40); min_retained_bps and min_margin_bps (1–10000); max_uncertain_bps (0–10000); max_group_loss_minor (0–10^12 COP centavos). Strict integers, no booleans or defaults. These are reviewer inputs, not approved production policy. Policy digest identifies the exact input. The 40-order limit is the existing ICO-04 cohort limit, not a statistically valid sample size.

## Indicators

Per variant and campaign, and pooled paid-attributed cohort: placed and retained CPA; retained, failed/cancelled and return rates; retained ROAS; contribution and margin before unallocated experiment fixed costs. Ratios are reduced exact numerator/denominator, or null for zero denominator. Pooled metrics are derived from sums, never average ratios. Gross ROAS and delivery rate are explicitly null: ICO-04 has no comparable gross attributed income or independent delivered count; retained rate is not a physical delivery rate. Do not equate canceled/failed with exclusively delivery failures. Reported provider conversions do not count as sales. All monetary amounts are integer COP centavos.

Paid-attributed cohorts exclude organic, ambiguous and unattributed outcomes; these are presented separately and their revenue is never added to paid ROAS. All ad spend is retained in the paid cohort. Fixed test cost is not allocated to variants or campaigns, so their contribution is before fixed cost, not full profitability. The overall experiment uses every outcome and all costs, including fixed cost once. A positive group contribution can coexist with a negative experiment result. No incremental lift or causal inference.

## Review gates

For campaign/variant, observed loss strictly above the explicit cap yields suspend-review even with insufficient data. Otherwise hold-review if paid sample is too small, uncertain attribution exceeds the threshold (ambiguous + unattributed placed orders / all placed orders) or spend is zero. Otherwise optimize-review if contribution is nonpositive, retained rate or margin is below threshold, or observed CPA exceeds the original IC-01 stress target (including infeasible target). Passing every condition only yields candidate-review before fixed costs. No winners, rankings, scaling, budget increase, platform action or new campaign approval.

At experiment level, suspend-review if frozen loss cap exceeded, explicit policy cap exceeded after fixed cost, or any observed group exceeded its cap. Otherwise optimize-review if overall contribution is nonpositive, falls below frozen stress, or misses margin/retention thresholds. Otherwise hold-review; IC-06/ICO-06 remains the authoritative path for prospective product recommendations and reviewed transitions. Evidence gaps are always visible independently. All outputs are historical and descriptive, not a live pause command. No campaign/variant inference of significance, randomization, or independent comparable cohorts.

## Provenance

Output contains archive/revision/head, experiment/product/platform, period, baseline/manifest/metrics/sales/attribution digests and policy digest; no order pseudonyms, click timestamps or individual settlement refs. Policy and review input are local assertions; no external authentication. Exact digest references allow an operator to retain review evidence separately. No persisted decision or new lifecycle, no independent decision authority. Repeat evaluations on the same verified snapshot and policy are deterministic; changed ledger revision requires re-review. Do not combine projections of the same experiment.

## Validation

Five new tests use an actual temporary ICO ledger and MKT-03 synthetic fixture, checking exact ratios, losses despite high ROAS, insufficient and ambiguous attribution, zero orders, loss precedence, policy boundaries, and no scale or winner authority. Test file was committed first, but no red/green local run is available (clone blocked by DNS). MKT-03 Foundation checks passed (46342355794); new cumulative CI pending.

Next: MKT-05 private marketing center using aggregate projection; no production deployment.
