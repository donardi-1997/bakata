"""Observed results of one bounded commercial experiment.

Pure validation and normalization of a reconciled observation: order
counts, money in COP cents and the derived diagnostics are recomputed
here and the embedded IC-01 outcome must be exactly the one implied by
them (validated by the existing commercial_experiment.outcome()).

It never reads sales, never launches campaigns and never authorizes
commerce. Small samples only support descriptive statements; the
observation carries no significance, lift or demand claim.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from .commercial_experiment import (
    MAX_MINOR, OUTCOME_FIELDS, OUTCOME_SCHEMA, REF, outcome as experiment_outcome,
)
from .commercial_experiment_preregistration import BINDING_FIELDS
from .experiment_learning import day

SCHEMA = "bakata-experiment-observation-v1"
DIGEST = "observation_sha256"
MAX_ORDERS = 1000000
MAX_WINDOW_DAYS = 90
CHECKPOINTS = ("safety", "interim", "final")

OBSERVATION_FIELDS = (
    "schema", "experiment_ref", "stage2_binding", "pre_registration_sha256",
    "baseline_sha256", "product_ref", "attribution_ref", "authorization_ref",
    "window", "as_of", "recorded_on", "maturity_days", "matured",
    "checkpoint_kind", "placed_orders", "retained_orders", "returned_orders",
    "failed_delivery_orders", "retained_revenue_minor", "retained_cost_minor",
    "failed_delivery_loss_minor", "return_loss_minor", "ad_spend_minor",
    "fixed_test_cost_minor", "contribution_minor", "spend_total_minor",
    "realized_loss_minor", "cac_ad_minor", "cac_total_minor",
    "cac_retained_minor", "margin_bps", "retention_bps", "return_bps",
    "failed_bps", "evidence_ref", "sales_sha256", "reconciled",
    "source_authenticated", "supersedes_observation_ref", "ic01_outcome",
    "commercial_authorized",
)

# A margin in bps cannot be meaningful outside this guard: it only catches
# absurd derived values, it is not a commercial threshold.
MIN_MARGIN_BPS = -10**12
MAX_MARGIN_BPS = 10000

_HASH = re.compile(r"[0-9a-f]{64}")


def _hash(value):
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise ValueError("Expected lowercase SHA-256")
    return value


def _ref(value):
    # Same opaque-reference policy as the experiment plan/outcome (colon ok).
    if not isinstance(value, str) or REF.fullmatch(value) is None:
        raise ValueError("Invalid opaque reference")
    return value


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")
    return value


def _binding(raw):
    if not isinstance(raw, dict) or set(raw) != set(BINDING_FIELDS):
        raise ValueError("Invalid stage-2 binding")
    layer = raw["pareto_layer"]
    if type(layer) is not int or layer < 1:
        raise ValueError("Pareto layer must be a positive integer")
    return {
        "identity": _hash(raw["identity"]),
        "prequal_evaluation_id": _hash(raw["prequal_evaluation_id"]),
        "population_sha256": _hash(raw["population_sha256"]),
        "stage2_config_sha256": _hash(raw["stage2_config_sha256"]),
        "pareto_layer": layer,
    }


def _epoch(date_value):
    parsed = day(date_value)
    return int(datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc).timestamp())


def _div(numerator, denominator):
    if denominator == 0:
        return None
    return numerator // denominator


def report(data, *, today):
    """Validate one observation and return it with ``observation_sha256``.

    ``today`` is the caller-supplied UTC date: a recorded date after it is a
    future observation and is rejected. Every derived field is recomputed
    from the raw counts and money; the embedded IC-01 outcome must match the
    recomputed one exactly.
    """
    if not isinstance(data, dict) or set(data) != set(OBSERVATION_FIELDS):
        raise ValueError("Unexpected experiment observation")
    if data["schema"] != SCHEMA:
        raise ValueError("Unsupported observation schema")
    reference = day(today)
    experiment_ref = data["experiment_ref"]
    # Same reference policy as the experiment plan/outcome.
    if not isinstance(experiment_ref, str) or REF.fullmatch(experiment_ref) is None:
        raise ValueError("Invalid experiment reference")
    binding = _binding(data["stage2_binding"])
    for key in ("pre_registration_sha256", "baseline_sha256"):
        _hash(data[key])
    for key in ("product_ref", "attribution_ref", "authorization_ref"):
        _ref(data[key])
    window = data["window"]
    if not isinstance(window, dict) or set(window) != {"starts_on", "ends_on"}:
        raise ValueError("Invalid observation window")
    starts, ends = day(window["starts_on"]), day(window["ends_on"])
    if not starts < ends or (ends - starts).days > MAX_WINDOW_DAYS:
        raise ValueError("Invalid observation window")
    as_of, recorded = day(data["as_of"]), day(data["recorded_on"])
    if not starts <= as_of <= ends or recorded < as_of:
        raise ValueError("Observation dates fall outside the experiment window")
    if recorded > reference:
        raise ValueError("Recorded date cannot be in the future")
    # A zero-day maturity would close an experiment the day its window ends,
    # before any return/settlement lag: the learning ledger requires >= 1.
    maturity = _integer(data["maturity_days"], 1, MAX_WINDOW_DAYS)
    matured = (recorded - ends).days >= maturity
    if data["matured"] is not matured:
        raise ValueError("Maturity flag must match the recorded date")
    if data["checkpoint_kind"] not in CHECKPOINTS:
        raise ValueError("Unknown checkpoint kind")
    if data["checkpoint_kind"] == "final" and not (matured and data["reconciled"] is True):
        raise ValueError("A final checkpoint requires matured, reconciled evidence")

    placed = _integer(data["placed_orders"], 0, MAX_ORDERS)
    retained = _integer(data["retained_orders"], 0, placed)
    returned = _integer(data["returned_orders"], 0, placed - retained)
    failed = _integer(data["failed_delivery_orders"], 0, placed - retained - returned)
    if retained + returned + failed != placed:
        raise ValueError("Terminal order outcomes must sum to placed orders")

    money = {}
    for key in ("retained_revenue_minor", "retained_cost_minor", "failed_delivery_loss_minor",
                "return_loss_minor", "ad_spend_minor", "fixed_test_cost_minor"):
        money[key] = _integer(data[key], 0, MAX_MINOR)
    if money["retained_revenue_minor"] > 0 and retained == 0:
        raise ValueError("Revenue requires retained orders")
    if money["retained_cost_minor"] > 0 and retained == 0:
        raise ValueError("Retained cost requires retained orders")
    if money["return_loss_minor"] > 0 and returned == 0:
        raise ValueError("Return loss requires returned orders")
    if money["failed_delivery_loss_minor"] > 0 and failed == 0:
        raise ValueError("Failed-delivery loss requires failed orders")

    contribution = (money["retained_revenue_minor"] - money["retained_cost_minor"]
                    - money["failed_delivery_loss_minor"] - money["return_loss_minor"]
                    - money["ad_spend_minor"] - money["fixed_test_cost_minor"])
    spend_total = money["ad_spend_minor"] + money["fixed_test_cost_minor"]
    derived = {
        "contribution_minor": contribution,
        "spend_total_minor": spend_total,
        "realized_loss_minor": max(0, -contribution),
        "cac_ad_minor": _div(money["ad_spend_minor"], placed),
        "cac_total_minor": _div(spend_total, placed),
        "cac_retained_minor": _div(money["ad_spend_minor"], retained),
        "margin_bps": _div(contribution * 10000, money["retained_revenue_minor"]),
        "retention_bps": _div(retained * 10000, placed),
        "return_bps": _div(returned * 10000, placed),
        "failed_bps": _div(failed * 10000, placed),
    }
    for key, expected in derived.items():
        if type(data[key]) is not type(expected) or data[key] != expected:
            raise ValueError("Derived observation field does not match: " + key)
    margin = derived["margin_bps"]
    if margin is not None and not MIN_MARGIN_BPS <= margin <= MAX_MARGIN_BPS:
        raise ValueError("Margin bps out of guard range")

    if data["reconciled"] is not True:
        raise ValueError("Only reconciled observations are accepted")
    if data["source_authenticated"] is not False:
        raise ValueError("The source is never authenticated by this contract")
    if data["commercial_authorized"] is not False:
        raise ValueError("An observation never authorizes commerce")
    _ref(data["evidence_ref"])
    if data["sales_sha256"] is not None:
        _hash(data["sales_sha256"])
    elif data["checkpoint_kind"] == "final":
        raise ValueError("A final observation must bind the reviewed sales digest")
    if data["supersedes_observation_ref"] is not None:
        _ref(data["supersedes_observation_ref"])

    expected_outcome = {
        "schema": OUTCOME_SCHEMA,
        "experiment_ref": data["experiment_ref"],
        "as_of": _epoch(data["as_of"]),
        "orders": placed,
        "retained": retained,
        "revenue_minor": money["retained_revenue_minor"],
        "spend_minor": spend_total,
        "contribution_minor": contribution,
        "cpa_minor": derived["cac_ad_minor"],
        "reconciled": True,
    }
    if not isinstance(data["ic01_outcome"], dict) or set(data["ic01_outcome"]) != set(OUTCOME_FIELDS):
        raise ValueError("Unexpected IC-01 outcome")
    experiment_outcome(data["ic01_outcome"])
    if data["ic01_outcome"] != expected_outcome:
        raise ValueError("IC-01 outcome must equal the recomputed observation")

    document = dict(data)
    # Deep-copy the nested outcome: the returned document must never share
    # mutable state with the caller's input (the digest would go stale).
    document["ic01_outcome"] = json.loads(json.dumps(data["ic01_outcome"], sort_keys=True))
    document["stage2_binding"] = binding
    document["window"] = {"starts_on": starts.isoformat(), "ends_on": ends.isoformat()}
    document["as_of"] = as_of.isoformat()
    document["recorded_on"] = recorded.isoformat()
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {**document, DIGEST: hashlib.sha256(canonical.encode("ascii")).hexdigest()}
