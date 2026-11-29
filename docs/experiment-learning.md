# IC-05 — Learning from reconciled experiments

Offline descriptive review of frozen IC-01 plans and operator-supplied terminal outcomes. Complements the existing prospective rubric calibration module; does not change scoring weights, train a model, ingest orders, store records, call AWS or mutate WooCommerce. Run from services/intelligence:

```sh
python3 -m intelligence.experiment_learning < /private/experiment-review.json
python3 -m unittest discover -s tests -p 'test_experiment_learning.py' -v
```

Input object: currency (COP), as_of (UTC canonical ISO date), policy_ref, maturity_days (1–90, explicit return/settlement review lag after end), min_completed (2–100, explicit descriptive threshold), experiments (1–100). Each experiment has baseline, baseline_sha256, actual. Baseline fields: experiment_ref, product_ref, attribution_ref, frozen_on, starts_on, ends_on (exclusive, window at most 90 days), campaign (complete IC-01 input). Baseline must be frozen before starts_on and not in the future. Compute baseline_sha256 with baseline_digest(baseline) at registration and retain the digest separately in a trusted append-only system before launch. A supplied hash merely checks consistency, not prior existence, authenticity or non-tampering if both are replaced. No persistent registration exists here; prospective timing is an operator assertion.

Actual is null while pending or missing. Otherwise fields are evidence_ref, recorded_on, reconciled (literal true), placed_orders, retained_orders, failed_delivery_orders, returned_orders, retained_revenue_minor, retained_cost_minor, failed_delivery_loss_minor, return_loss_minor, ad_spend_minor, fixed_test_cost_minor. All amounts in COP centavos; actual aggregates are bounded nonnegative integers up to 10^17, placed orders up to 100000. The operator must reconcile all placed orders to mutually exclusive terminal outcomes, actual retained revenue and net costs (including tax, shipping, recovery, refunds and fees under the same restricted IC-01 model), and full advertising and allocated fixed test costs, with no double counting. No partial refunds or residual revenue on failed/returned orders modeled. Zero orders can still incur ad and fixed costs, but no outcome-specific amounts. CPA and outcome proportions are then null, not zero. Actuals require maturity and recording on/before as_of. Pending and overdue missing actuals are separate states. Malformed, immature or unreconciled actuals reject the batch. Experiment, attribution and actual evidence references must be unique within batch; references do not prove nonoverlap or completeness. Operator must verify no duplicated orders/spend across experiments and provide the whole planned cohort, including failures. Strict JSON keys, no duplicates; input <=512 KiB.

## Profit bridge

Recompute the frozen base/stress plans. Actual net is retained revenue minus retained cost, failed/return loss, ad spend and fixed cost. Compare actual with base projection and stress scenario (not a prediction interval). Decompose actual-minus-base into five exact rational components:

- volume: change from planned to actual order count at planned base mix, unit economics and CPA; hold fixed cost constant;
- outcome_mix: actual counts valued at planned unit contributions minus expected contribution at actual volume;
- revenue_and_non_ad_cost: actual pre-ad contribution minus actual mix valued at planned unit contributions;
- advertising: actual volume times planned CPA minus actual ad spend;
- fixed_cost: planned minus actual fixed costs.

Sum equals total net error, without premature rounding. Positive component means actual net improved versus plan, negative worsened. CPA error is actual spend per placed order minus planned CPA; outcome rate errors are actual proportions minus planned proportions (multiply by 100 for percentage points). Report flags for actual below planned stress, realized loss beyond declared plan cap, and volume mismatch. Stress comparison is total at original planned volume; it is not normalized performance or statistical calibration. Zero-order losses remain included. All amounts/rates with possible fractions use numerator/denominator objects.

Only when every submitted experiment has mature reconciled actuals and min_completed is satisfied, emit descriptive batch summary: realized net, mean signed and absolute net error per experiment (unweighted), counts below stress, above loss cap and zero orders. No confidence intervals, no causal claims, no score changes; small or selectively supplied cohorts cannot validate a forecast. All authorization/authentication flags false. Actuals can differ from declared costs/volume; prior loss caps are not guaranteed.

Synthetic example from IC-01: planned net COP 127,500; actual eight placed, five retained, two failed, one returned, revenue COP 450,000, retained costs 250,000, failed loss 30,000, return loss 20,000, advertising 144,000 and fixed 12,000 gives actual net -6,000. Error -133,500, attributable to volume -27,500, mix -80,000, revenue/non-ad cost 0, advertising -24,000 and fixed -2,000. Actual CPA 18,000 vs planned 15,000. Example only, not real results or policy.

Tests cover exact reconciliation, missing/immature/zero orders, cost drift, digest mismatch, dates, duplicate references, deterministic exact fractions and CLI rejection. Foundation checks discover tests automatically. Next: approved decision policy for scale/hold/stop, prospective baseline ledger and actual ingestion after authorized review.
