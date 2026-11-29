# IC-01 — Offline campaign economics

Scenario calculator for Bakatá's early product experiments, not a sales forecast or a replacement for the evidence-linked profitability dossier. No AWS, provider, advertising or WooCommerce connection, storage, credentials or mutations. Uses only Python's standard library.

## Input

Run from `services/intelligence`:

```sh
python3 -m intelligence.campaign_economics < /private/campaign-scenario.json
```

Synthetic example (all monetary values are **COP centavos**, not pesos; no implied defaults):

```json
{
  "currency": "COP",
  "assumption_ref": "synthetic-test",
  "costs": {
    "sale_price_minor": 9000000,
    "retained_cost_minor": 5000000,
    "failed_delivery_loss_minor": 1500000,
    "return_loss_minor": 2000000
  },
  "plan": {
    "placed_orders": 10,
    "ad_cpa_minor": 1500000,
    "fixed_test_cost_minor": 1000000,
    "max_loss_minor": 36000000,
    "target_profit_per_placed_order_minor": 100000
  },
  "scenarios": {
    "base": {"retained_bps": 8000, "failed_delivery_bps": 1500, "returned_bps": 500},
    "stress": {"retained_bps": 6000, "failed_delivery_bps": 3000, "returned_bps": 1000}
  }
}
```

Each placed order ends in exactly one of three mutually exclusive terminal outcomes: retained sale (after the return window), failed delivery/cancellation without retained revenue, or fully refunded return. Assign partial refunds, cancellations with residual income or other outcomes only after adopting an explicit compatible net-cost model; this version does not model them separately. Scenario rates are unconditional per placed order and sum to 10,000 basis points. Stress cannot improve retained rate or expected profit; identical scenarios are allowed but provide no sensitivity evidence.

Retained cost aggregates supplier, shipping, fees, taxes borne, and other actual non-ad costs of a retained sale; failed/returned losses are net non-ad costs after any supplier/carrier recovery, with zero retained sales revenue. Include all relevant non-ad variable costs once. Do not reuse a reserve-weighted contribution from `UnitEconomics`: that would double count returns; reconcile independent costs first. No conversion of observed catalogue prices to supplier costs. An opaque assumption reference documents operator provenance, not verification. CPA is advertising spend per **placed** order, not per retained order. Fixed test cost excludes the costs already counted and must be explicitly allocated. An explicit zero is a real assumption, never a missing-value default.

## Computation

For retained, failed, returned, respectively, per-order pre-ad contributions are `sale - retained cost`, `-failed loss`, `-return loss`. Weight by outcome bps to obtain expected contribution. Expected test result is that contribution times placed orders, less all planned advertising and fixed test cost. It is modeled contribution after the stated test costs, not accounting net income or cash flow. No rounding before comparison: expected values have integer numerators over 10,000; monetary floors are toward negative infinity. Break-even and target CPA are the greatest integral minor-unit amounts satisfying nonnegative or target expected test profit, including fixed cost. `null` means no feasible nonnegative CPA, not zero. Gross expected retained revenue is before deductions; its numerator shares the denominator with expected retained orders and expected profit.

Worst-case loss assumes every planned order reaches the most costly outcome, even if its assumed probability is zero. Maximum CPA under the declared loss cap and maximum order count at the declared CPA use this same conservative bound, with the latter capped at 100,000 model orders. This bound is conditional on fixed order count, CPA and costs; it does not control real ad budgets, overspend, failed acquisition without an order, payment timing, supplier prices, or liabilities beyond the inputs. No confidence intervals or inferred probabilities. No automatic campaign activation.

A scenario is `scenario-review-ready` only if expected test profit is strictly positive, meets the explicit target and worst modeled loss does not exceed the cap. Both scenarios must pass for the report to be review-ready; this is never an approval. The report always marks `forecast_validated`, `spend_authorized`, and `woo_mutation` false. Inputs are bounded (1–100,000 placed orders, amounts up to 10^12 minor units, JSON up to 32 KiB), strict keys, no booleans or floats in integer fields, no duplicate keys. Invalid input yields no partial report and a generic error.

For the example, expected contribution after stated campaign costs is COP 127,500 base and COP 15,000 stress; break-even CPA is COP 27,750 and COP 16,500 respectively; loss bound is COP 360,000 in both. Rates, loss cap and targets are synthetic, not Bakatá policy. Real order outcomes, advertising attribution, independently reviewed costs, settlement/cash flow, and explicit risk policy are required before decisions. Next: product-linked reviewed assumption records, portfolio budget allocation, and realized cohort calibration, still offline by default.

## Verification

```sh
python3 -m unittest discover -s tests -p 'test_campaign_economics.py' -v
```

Tests include fractional and negative amounts, exact threshold boundaries, exhaustive small-input comparison with enumerated integer CPA and outcomes, zero vs infeasible caps, invalid/missing inputs, adversarial scenario ordering, and stdin contract. The existing Foundation checks discover the suite automatically.
