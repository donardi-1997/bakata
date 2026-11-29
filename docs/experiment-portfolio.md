# IC-02 — Experimental portfolio planning

Offline, deterministic allocation of indivisible candidate test plans, using the IC-01 campaign calculator. No advertising, provider, AWS, WooCommerce, database or network calls. This is a proposal for human review, not spend authorization or a cash-flow model.

Run from `services/intelligence`:

```sh
python3 -m intelligence.experiment_portfolio < /private/portfolio.json
python3 -m unittest discover -s tests -p 'test_experiment_portfolio.py' -v
```

The input object has exactly `currency` (COP), `policy_ref` (opaque reviewed policy reference), `policy` and `candidates` (1–100). JSON input is limited to 256 KiB; duplicate keys, invalid types, duplicate product identities and missing fields reject the entire batch. Each candidate has exactly `product_ref`, `supplier_ref`, `category_ref`, `score_bps`, `score_ref`, and `campaign` (the full IC-01 input, not its output). References are ASCII opaque identifiers. Product references must uniquely identify products across the whole planning universe; supplier and category references must be canonical, not aliases. Scores are supplied by the operator (0–10000 bps, or null with null reference); this version does not verify score provenance, identity linkage, comparable rubric, freshness, stock or commercial decisions. Do not treat a score reference as evidence validation. Missing score blocks selection; missing campaign inputs reject the batch.

Explicit policy fields (no defaults; amounts in COP centavos):

| Field | Meaning |
| --- | --- |
| available_direct_spend_minor | Remaining planned advertising plus fixed test costs |
| available_loss_minor | Remaining aggregate modeled worst-case loss |
| max_supplier_loss_minor | Remaining modeled loss permitted per supplier for this batch |
| max_products | Maximum selected product count |
| max_per_supplier | Maximum selected count per supplier |
| max_per_category | Maximum selected count per category |
| min_score_bps | Minimum reviewed score |

All monetary policy bounds are integers 0–10^12; count bounds 1–100 and score threshold 1–10000. Operator must deduct outstanding commitments and other allocations before setting limits; no ledger or concurrent reservation exists. If supplier-specific remaining caps differ, use a conservative common minimum or defer this batch. Direct spending and worst-case loss are separate constraints with overlapping costs, not additive measures of cash required. Supplier prepayments, settlement delays, working capital, taxes and real spending controls require separate assessment.

## Selection

Recompute both IC-01 scenarios; block candidates missing a score, below its threshold, or failing any scenario gate. Rank eligible plans by descending score, zero modeled loss first within equal score, then descending exact stress expected profit / modeled worst-case loss, descending stress expected profit and ascending product reference. The ratio uses integer numerators and rational arithmetic, never rounded display numbers. Select whole plans greedily in that order while respecting all six limits. Skip an oversized plan and continue; never shrink a plan or credit projected gains against risk. This is a transparent heuristic, not globally optimal knapsack allocation. No cross-batch selection or portfolio risk diversification is assumed; sum of the individual worst losses is the modeled downside even if losses are correlated.

The report gives ranked candidates, exact reasons for blocking or skipping, chosen IDs, costs, aggregate stress/base net numerators over 10000, remaining budgets and group exposure. `portfolio-review-ready` only means at least one plan fits these declared assumptions; `evidence_validated`, `spend_authorized`, and `woo_mutation` are always false. Empty selection has zero projected profit. No real spend, reservation, import or approval occurs.

Synthetic example: two copies of the IC-01 example with different product references, explicit score 8000, and caps of COP 320,000 direct spend, COP 720,000 loss, and two candidates fit exactly. Combined modeled base/stress contribution is COP 255,000 / 30,000; a third equivalent plan is skipped. This is not Bakatá policy or a forecast. Next: connect revalidated scoring evidence to assumptions, add settlement and actual cohort metrics, and persistent budget reservations only after a reviewed policy.
