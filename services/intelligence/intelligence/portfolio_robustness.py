"""Portfolio robustness classification over profitability scenario outputs.

``E_CM_ship_cop``, ``CAC_max_cop`` and ``r_star_bps`` are computed by the
existing CommercialProfitability engine; this module only classifies those
outputs. Scenarios are hypotheses approved for simulation, never confirmed
costs, and classification never authorizes commerce. Pure function: no
network, clock, randomness or I/O. Validation follows the strict
``fullmatch`` / ``type is int`` idiom of ``commercial_experiment`` and
``references`` (so bools are never accepted as ints).

An ``insufficient_data`` verdict requires the row layer to reach
``policy["min_layer"]``. Below that threshold a missing value simply fails
its own condition (positive contribution / CAC headroom / refusal headroom)
instead of producing ``insufficient_data``.
"""
import re

SCHEMA = "bakata-portfolio-robustness-v1"
SCENARIOS = ("conservative", "base", "favorable")
CLASSIFICATIONS = ("robust_favorable", "base_only", "not_favorable",
                   "insufficient_data")
ROW_FIELDS = ("identity", "pareto_layer", "scenarios")
SCENARIO_FIELDS = ("status", "E_CM_ship_cop", "CAC_max_cop", "r_star_bps",
                   "refusal_bps", "planned_cac_cop")
POLICY_FIELDS = ("min_layer", "require_positive_contribution",
                 "require_cac_headroom", "require_refusal_headroom")
REQUIRE_FIELDS = POLICY_FIELDS[1:]
STATUSES = ("computed", "insufficient_cost_data")
MAX_ROWS = 10000
_IDENTITY = re.compile(r"[0-9a-f]{64}")


def _exact(value, fields, message):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError(message)


def _bounded_int(value, low, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _int_or_none(value):
    return value is None or type(value) is int


def _policy(policy):
    _exact(policy, POLICY_FIELDS, "Invalid portfolio robustness policy")
    if not _bounded_int(policy["min_layer"], 1, 1000):
        raise ValueError("Invalid portfolio robustness policy")
    # The policy may only be hardened; the conservative requirements are
    # the minimum acceptable, so relaxing any of them is rejected.
    if any(policy[field] is not True for field in REQUIRE_FIELDS):
        raise ValueError("Portfolio robustness policy may only be hardened")
    return {field: policy[field] for field in POLICY_FIELDS}


def _scenario(value):
    _exact(value, SCENARIO_FIELDS, "Invalid portfolio robustness scenario")
    if (not isinstance(value["status"], str) or value["status"] not in STATUSES
            or not all(_int_or_none(value[field]) for field in
                       ("E_CM_ship_cop", "CAC_max_cop", "r_star_bps"))
            or not _bounded_int(value["refusal_bps"], 0, 10000)
            or not _bounded_int(value["planned_cac_cop"], 0)):
        raise ValueError("Invalid portfolio robustness scenario")
    return {field: value[field] for field in SCENARIO_FIELDS}


def _row(value):
    _exact(value, ROW_FIELDS, "Invalid portfolio robustness row")
    if (not isinstance(value["identity"], str)
            or _IDENTITY.fullmatch(value["identity"]) is None
            or not _bounded_int(value["pareto_layer"], 1)):
        raise ValueError("Invalid portfolio robustness row")
    _exact(value["scenarios"], SCENARIOS, "Invalid portfolio robustness scenarios")
    return {
        "identity": value["identity"],
        "pareto_layer": value["pareto_layer"],
        "scenarios": {name: _scenario(value["scenarios"][name]) for name in SCENARIOS},
    }


def _positive(scenario):
    contribution = scenario["E_CM_ship_cop"]
    return contribution is not None and contribution > 0


def _cac_headroom_ok(scenario):
    cac_max = scenario["CAC_max_cop"]
    return cac_max is not None and cac_max >= scenario["planned_cac_cop"]


def _refusal_headroom_ok(scenario):
    r_star = scenario["r_star_bps"]
    return r_star is not None and r_star > scenario["refusal_bps"]


def _kept(scenario):
    return (_positive(scenario) and _cac_headroom_ok(scenario)
            and _refusal_headroom_ok(scenario))


def _conservative_reasons(scenario):
    return [
        "conservative-positive-contribution" if _positive(scenario)
        else "conservative-negative-contribution",
        "conservative-cac-headroom" if _cac_headroom_ok(scenario)
        else "conservative-cac-exceeded",
        "conservative-refusal-headroom" if _refusal_headroom_ok(scenario)
        else "conservative-refusal-exceeded",
    ]


def _incomplete(scenarios):
    return any(scenario["status"] != "computed"
               or scenario["E_CM_ship_cop"] is None
               or scenario["CAC_max_cop"] is None
               or scenario["r_star_bps"] is None
               for scenario in scenarios.values())


def classify(rows, *, policy):
    """Classify portfolio rows by conservative/base scenario robustness."""
    checked_policy = _policy(policy)
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError("Invalid portfolio robustness rows")
    validated = []
    seen = set()
    for raw in rows:
        row = _row(raw)
        if row["identity"] in seen:
            raise ValueError("Duplicate portfolio robustness identity")
        seen.add(row["identity"])
        validated.append(row)
    validated.sort(key=lambda row: row["identity"])

    counts = {name: 0 for name in CLASSIFICATIONS}
    by_layer_counts = {}
    out_rows = []
    for row in validated:
        conservative = row["scenarios"]["conservative"]
        base = row["scenarios"]["base"]
        if (row["pareto_layer"] >= checked_policy["min_layer"]
                and _incomplete(row["scenarios"])):
            classification = "insufficient_data"
            reasons = ["missing_cost_data"]
        elif _kept(conservative):
            classification = "robust_favorable"
            reasons = _conservative_reasons(conservative)
        else:
            classification = "base_only" if _kept(base) else "not_favorable"
            reasons = _conservative_reasons(conservative)
            reasons.append("base-positive-contribution" if _positive(base)
                           else "base-negative-contribution")
        counts[classification] += 1
        layer_counts = by_layer_counts.setdefault(row["pareto_layer"], {})
        layer_counts[classification] = layer_counts.get(classification, 0) + 1
        cac_max = conservative["CAC_max_cop"]
        r_star = conservative["r_star_bps"]
        out_rows.append({
            "identity": row["identity"],
            "pareto_layer": row["pareto_layer"],
            "classification": classification,
            "reasons": reasons,
            "kept": classification == "robust_favorable",
            "conservative": {
                "E_CM_ship_cop": conservative["E_CM_ship_cop"],
                "CAC_max_cop": cac_max,
                "r_star_bps": r_star,
                "refusal_bps": conservative["refusal_bps"],
                "planned_cac_cop": conservative["planned_cac_cop"],
                "cac_headroom_cop": (cac_max - conservative["planned_cac_cop"]
                                     if cac_max is not None else None),
                "refusal_headroom_bps": (r_star - conservative["refusal_bps"]
                                         if r_star is not None else None),
            },
        })

    by_layer = {
        layer: {name: by_layer_counts[layer][name] for name in CLASSIFICATIONS
                if name in by_layer_counts[layer]}
        for layer in sorted(by_layer_counts)
    }
    return {
        "schema": SCHEMA,
        "policy": checked_policy,
        "rows": out_rows,
        "counts": counts,
        "by_layer": by_layer,
        "scenarios_are_hypotheses": True,
        "commercial_authorized": False,
    }
