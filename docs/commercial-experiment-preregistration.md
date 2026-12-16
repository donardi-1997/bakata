# Commercial experiment pre-registration (offline contract)

Pure, offline contract that freezes a bounded commercial experiment *before*
launch: the existing IC-01 plan, its Stage-2 binding, a requested budget, the
stopping vocabulary and the evidence that will be required. It reuses
`commercial_experiment.plan()`/`METRICS`, `experiment_learning.day()`,
`references.ref()` and `campaign_economics.MAX_MINOR` without duplicating them.

`report()` performs no I/O, reads no clock, calls no network and uses no
randomness. It never reserves money, contacts a provider, mutates WooCommerce
or authorizes commerce: all five authorization flags are always `false`.

## API

```python
from intelligence.commercial_experiment_preregistration import report

result = report(data, today="2026-12-16")  # today is keyword-only
```

`today` is the caller-supplied UTC date. The returned value is the normalized
document plus `pre_registration_sha256`. Invalid input raises `ValueError`.

## Document

The top-level key set is exact (no extra or missing keys):

`schema` (`bakata-commercial-experiment-preregistration-v1`), `mode`
(`offline-preregistration`), `pre_registration_ref`, `registered_on`,
`operator_ref`, `stage2_binding`, `plan`, `window`, `budget`,
`expected_metrics`, `stopping`, `required_evidence`,
`evidence_authenticated`, `spend_authorized`, `execution_authorized`,
`publication_authorized`, `commercial_authorized`.

- `stage2_binding`: exactly `identity`, `prequal_evaluation_id`,
  `population_sha256`, `stage2_config_sha256`, `pareto_layer`. The four hashes
  are lowercase 64-character hex; the layer is a positive integer.
- `plan`: validated unchanged by `commercial_experiment.plan()` (its schema,
  metrics, caps and mandatory `reversible=true` still apply).
- `window`: `starts_on`, `ends_on` (end exclusive).
- `budget`: `policy_ref`, `requested_direct_spend_minor`,
  `requested_loss_minor`.
- `expected_metrics`: 1–4 unique values from `METRICS`, including the plan's
  success metric. Normalized to `METRICS` order.
- `required_evidence`: 1–8 unique values from the closed list below.
  Normalized to list order.
- `stopping`: exactly the seven rules below.
- References (`pre_registration_ref`, `operator_ref`, `policy_ref`) are opaque
  tokens matching `[A-Za-z0-9._-]{1,128}`; they are not identities.

## Digest

`pre_registration_sha256` is SHA-256 over the normalized document (without the
digest field) serialized as sorted-key, compact, ASCII JSON with
`allow_nan=False`. Key insertion order cannot change it. It is a consistency
reference, not a signature, authentication, trusted timestamp or proof that a
registration existed before launch; retain it in a trusted append-only system
outside this contract.

## Gates

| Gate | Rule |
|---|---|
| P01 | Exact top-level key set, schema and mode; canonical document at most 64 KiB. |
| P02 | Strict integers: `type(x) is int`, booleans rejected (layer, budget amounts; plan fields keep their own checks). |
| P03 | Opaque references valid for `pre_registration_ref`, `operator_ref`, `policy_ref`. |
| P04 | Exact Stage-2 binding keys, lowercase hex-64 hashes and integer layer ≥ 1. |
| P05 | `plan()` reused unchanged; `reversible` must be `true` as it already requires. |
| P06 | Canonical dates; `starts_on < ends_on`; at most 90 days; `registered_on <= today < starts_on`; `starts_on <= UTC date(plan.started_at) < ends_on`. |
| P07 | Budget amounts are COP centavos, 0–10^12 (`campaign_economics.MAX_MINOR`), and at most `plan.max_spend_minor` / `plan.max_loss_minor`. |
| P08 | 1–4 unique expected metrics from `METRICS`, including the plan success metric. |
| P09 | Exact stopping vocabulary with only the values allowed below. |
| P10 | 1–8 unique required evidence values; the first two are mandatory; attribution and metrics only together. |
| P11 | The five authorization flags are exactly `false` (`is False`, so `0` and `1` are rejected). |
| P12 | Recursively no denylisted key (`campaign`, `provider`, `account`, `credential`, `secret`, `token`, `url`, `pixel`, `checkout`, `order_id`, `customer`, `email`, `phone`, `address`) and no string value containing `http://` or `https://`. |
| P13 | Byte-for-byte deterministic digest for equivalent input. |

The size gate is defensive: every accepted field is already bounded well below
64 KiB, so tests exercise the rejection by lowering the module constant.

## Window and plan

`plan.started_at` is an epoch second (the IC-01 contract's UTC timestamp); the
window compares its UTC calendar date. The end date is exclusive: a plan
starting on `ends_on` is rejected, and the last second before it is accepted.
Registered on the same day as `today` is allowed; `today` on or after
`starts_on` is not.

## Stopping vocabulary

Exactly the keys produced by `commercial_experiment.decide()`:

| Rule | Allowed value |
|---|---|
| `stop-loss`, `stop-spend`, `stop-window` | `stop` only |
| `success` | `review` only |
| `continue` | `continue` only |
| `insufficient-data`, `review` | `review` or `stop` |

Values are only `stop`, `review` or `continue`. A preregistration may therefore
declare stricter escalation, never a softer one.

## Required evidence

Closed list: `bakata-sales-orders-v1`, `bakata-commercial-outcome-v1`,
`marketing-attribution-v1`, `marketing-metrics-v1`, `experiment-evidence-v1`.
Sales orders and commercial outcome are always mandatory; attribution and
metrics must be requested together. Requesting evidence is not proof that it
exists, is complete or is authentic.

## Budget

Amounts are COP centavos, bounded by `campaign_economics.MAX_MINOR` (10^12) and
by the IC-01 plan caps. This is a *requested* ceiling for later reservation by
the experiment budget ledger, not a reservation, payment or available balance;
the two caps overlap and must not be summed as capital needs.

## Denylist and URLs

The recursive scan runs before structural validation, so a denied key anywhere
in the input is rejected even when the exact-key check would also fail. It
prevents campaign/provider account data, credentials, customer identifiers and
links from entering a document that is meant to stay local and opaque.

## Synthetic example

```python
data = {
    "schema": "bakata-commercial-experiment-preregistration-v1",
    "mode": "offline-preregistration",
    "pre_registration_ref": "prereg-synthetic-1",
    "registered_on": "2026-12-16",
    "operator_ref": "operator-synthetic-1",
    "stage2_binding": {"identity": "a" * 64, "prequal_evaluation_id": "b" * 64,
                       "population_sha256": "c" * 64,
                       "stage2_config_sha256": "d" * 64, "pareto_layer": 1},
    "plan": {...},  # complete IC-01 plan, reversible=true
    "window": {"starts_on": "2026-12-20", "ends_on": "2026-12-30"},
    "budget": {"policy_ref": "policy-synthetic-1",
               "requested_direct_spend_minor": 400000,
               "requested_loss_minor": 150000},
    "expected_metrics": ["margin_bps", "cpa_minor"],
    "stopping": {"stop-loss": "stop", "stop-spend": "stop", "stop-window": "stop",
                 "insufficient-data": "review", "review": "review",
                 "success": "review", "continue": "continue"},
    "required_evidence": ["bakata-sales-orders-v1", "bakata-commercial-outcome-v1"],
    "evidence_authenticated": False, "spend_authorized": False,
    "execution_authorized": False, "publication_authorized": False,
    "commercial_authorized": False,
}
```

All hashes, amounts and references above are fictitious placeholders, not
Bakatá results, approved policy or real evidence.

## Limits

References are opaque and not unique across calls; there is no store, replay or
nonce here. `today` and the plan timestamp are trusted caller assertions, the
operator is not authenticated, and the requested budget is not enforced
against any provider. Nothing in this contract proves the experiment will be
reversible in practice or that its evidence will arrive. Keep the digest
externally, and require the separate authorization, budget and review flows
before any commercial action.

## Tests

From the repository root (PowerShell):

```powershell
$env:PYTHONPATH='services/intelligence'
python -m unittest discover -s services/intelligence/tests -p 'test_commercial_experiment_preregistration.py' -v
```

The suite covers a valid synthetic document, at least one rejection per gate
P01–P13, strict booleans, uppercase/short hashes, window boundaries, budget
caps, stopping escalation, evidence pairing, injected URLs and denylisted keys,
digest determinism under key reordering, non-mutation of the input, and the
keyword-only `today` argument. No network, clock or Bakatá data is used.

## Learning maturity gate

`services/intelligence/intelligence/learning_readiness.py` decides when the
learning stage (ABC/XYZ) may begin, reusing the methodology rule: at least 12
matured monthly buckets plus pre-registered ABC/XYZ conventions (opaque
reference). It returns `ready`, the month count, first/last month, explicit
blockers and `bandits_allowed=false` always. A missing month is not a bucket
and is never read as zero sales; month maturity is declared by the caller and
cannot be verified by this gate.
