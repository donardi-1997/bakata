"""Portfolio robustness classification over profitability scenario outputs.

``E_CM_ship_cop``, ``CAC_max_cop`` and ``r_star_bps`` are computed by the
existing CommercialProfitability engine; this module only classifies those
outputs into the A-D categories of
``docs/intelligence-economic-evaluation-procedure.md`` section 5. Scenarios
are hypotheses approved for simulation, never confirmed costs, and
classification never authorizes commerce. Pure function: no network, clock,
randomness or I/O. Validation follows the strict ``fullmatch`` /
``type is int`` idiom of ``commercial_experiment`` and ``references`` (so
bools are never accepted as ints).

Rule order per row:

- C ``pending_data``: any scenario is not ``computed``, any of
  ``E_CM_ship_cop`` / ``CAC_max_cop`` / ``r_star_bps`` is ``None``, or
  ``missing_codes`` is non-empty.
- D ``economic_discard``: all three scenarios computed and
  ``E_CM_ship_cop == 0`` in all three.
- A ``priority_review``: all three computed, ``E_CM_ship_cop > 0`` in
  conservative and base, positive CAC and refusal headrooms in conservative
  and base (exact ties are borderline, so they are not A), and no
  ``cac_max_nonpositive`` / ``r_star_negative`` flag in those two scenarios.
- B ``border_review``: every other fully computed case, including exact
  ties, sign changes between scenarios, flags, and negative contribution
  in every scenario (never discarded except by D).
"""
import re

SCHEMA = "bakata-portfolio-robustness-v1"
SCENARIOS = ("conservative", "base", "favorable")
DETAILED_SCENARIOS = ("conservative", "base")
CLASSIFICATIONS = ("A", "B", "C", "D")
CATEGORIES = {
    "A": "priority_review",
    "B": "border_review",
    "C": "pending_data",
    "D": "economic_discard",
}
ROW_FIELDS = ("identity", "pareto_layer", "missing_codes", "scenarios")
SCENARIO_FIELDS = ("status", "E_CM_ship_cop", "CAC_max_cop", "r_star_bps",
                   "refusal_bps", "planned_cac_cop")
STATUSES = ("computed", "insufficient_cost_data")
MAX_ROWS = 10000
MAX_MISSING_CODES = 20
MAX_CODE_LEN = 64
COP_BOUND = 10**13
R_STAR_BOUND = 10**6
_IDENTITY = re.compile(r"[0-9a-f]{64}")


def _exact(value, fields, message):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError(message)


def _bounded_int(value, low, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _int_or_none(value, low, high):
    return value is None or _bounded_int(value, low, high)


def _scenario(value):
    _exact(value, SCENARIO_FIELDS, "Invalid portfolio robustness scenario")
    if (not isinstance(value["status"], str) or value["status"] not in STATUSES
            or not _int_or_none(value["E_CM_ship_cop"], -COP_BOUND, COP_BOUND)
            or not _int_or_none(value["CAC_max_cop"], -COP_BOUND, COP_BOUND)
            or not _int_or_none(value["r_star_bps"], -R_STAR_BOUND, R_STAR_BOUND)
            or not _bounded_int(value["refusal_bps"], 0, 10000)
            or not _bounded_int(value["planned_cac_cop"], 0, COP_BOUND)):
        raise ValueError("Invalid portfolio robustness scenario")
    return {field: value[field] for field in SCENARIO_FIELDS}


def _missing_codes(value):
    if (not isinstance(value, list) or len(value) > MAX_MISSING_CODES
            or any(not isinstance(code, str) or not code
                   or len(code) > MAX_CODE_LEN for code in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid portfolio robustness missing codes")
    return list(value)


def _row(value):
    _exact(value, ROW_FIELDS, "Invalid portfolio robustness row")
    if (not isinstance(value["identity"], str)
            or _IDENTITY.fullmatch(value["identity"]) is None
            or not _bounded_int(value["pareto_layer"], 1)):
        raise ValueError("Invalid portfolio robustness row")
    _exact(value["scenarios"], SCENARIOS,
           "Invalid portfolio robustness scenarios")
    return {
        "identity": value["identity"],
        "pareto_layer": value["pareto_layer"],
        "missing_codes": _missing_codes(value["missing_codes"]),
        "scenarios": {name: _scenario(value["scenarios"][name]) for name in SCENARIOS},
    }


def _suffix(value):
    if value is None:
        return "unknown"
    if value > 0:
        return "positive"
    if value == 0:
        return "zero"
    return "negative"


def _headroom(value, baseline):
    return None if value is None else value - baseline


def _triple(scenario, detailed):
    if not detailed:
        return {
            "E_CM_ship_cop": scenario["E_CM_ship_cop"],
            "CAC_max_cop": scenario["CAC_max_cop"],
            "r_star_bps": scenario["r_star_bps"],
        }
    cac_max = scenario["CAC_max_cop"]
    r_star = scenario["r_star_bps"]
    return {
        "E_CM_ship_cop": scenario["E_CM_ship_cop"],
        "CAC_max_cop": cac_max,
        "r_star_bps": r_star,
        "refusal_bps": scenario["refusal_bps"],
        "planned_cac_cop": scenario["planned_cac_cop"],
        "cac_headroom_cop": _headroom(cac_max, scenario["planned_cac_cop"]),
        "refusal_headroom_bps": _headroom(r_star, scenario["refusal_bps"]),
        "cac_max_nonpositive": cac_max is not None and cac_max <= 0,
        "r_star_negative": r_star is not None and r_star < 0,
    }


def _reasons(row):
    reasons = set()
    if row["missing_codes"]:
        reasons.add("missing-codes-present")
    for name in SCENARIOS:
        if row["scenarios"][name]["status"] != "computed":
            reasons.add(f"scenario-not-computed:{name}")
    for name in DETAILED_SCENARIOS:
        scenario = row["scenarios"][name]
        cac_headroom = _headroom(
            scenario["CAC_max_cop"], scenario["planned_cac_cop"])
        refusal_headroom = _headroom(
            scenario["r_star_bps"], scenario["refusal_bps"])
        reasons.add(f"{name}-contribution-{_suffix(scenario['E_CM_ship_cop'])}")
        reasons.add(f"{name}-cac-headroom-{_suffix(cac_headroom)}")
        if scenario["CAC_max_cop"] is not None and scenario["CAC_max_cop"] <= 0:
            reasons.add(f"{name}-cac-max-nonpositive")
        reasons.add(f"{name}-refusal-headroom-{_suffix(refusal_headroom)}")
        if scenario["r_star_bps"] is not None and scenario["r_star_bps"] < 0:
            reasons.add(f"{name}-r-star-negative")
    return sorted(reasons)


def _incomplete(scenarios):
    return any(scenario["status"] != "computed"
               or scenario["E_CM_ship_cop"] is None
               or scenario["CAC_max_cop"] is None
               or scenario["r_star_bps"] is None
               for scenario in scenarios.values())


def _passes_priority(scenario):
    cac_max = scenario["CAC_max_cop"]
    r_star = scenario["r_star_bps"]
    return (
        scenario["E_CM_ship_cop"] > 0
        and cac_max - scenario["planned_cac_cop"] > 0
        and r_star - scenario["refusal_bps"] > 0
        and cac_max > 0
        and r_star >= 0
    )


def _classify_row(row):
    scenarios = row["scenarios"]
    if row["missing_codes"] or _incomplete(scenarios):
        classification = "C"
    elif all(scenarios[name]["E_CM_ship_cop"] == 0 for name in SCENARIOS):
        classification = "D"
    elif all(_passes_priority(scenarios[name]) for name in DETAILED_SCENARIOS):
        classification = "A"
    else:
        classification = "B"
    return {
        "identity": row["identity"],
        "pareto_layer": row["pareto_layer"],
        "classification": classification,
        "category": CATEGORIES[classification],
        "reasons": _reasons(row),
        "triples": {
            "conservative": _triple(scenarios["conservative"], True),
            "base": _triple(scenarios["base"], True),
            "favorable": _triple(scenarios["favorable"], False),
        },
    }


def classify(rows):
    """Classify portfolio rows into categories A-D. Scenarios are hypotheses."""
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
        out_row = _classify_row(row)
        classification = out_row["classification"]
        counts[classification] += 1
        layer_counts = by_layer_counts.setdefault(
            row["pareto_layer"], {name: 0 for name in CLASSIFICATIONS})
        layer_counts[classification] += 1
        out_rows.append(out_row)

    by_layer = {
        layer: by_layer_counts[layer] for layer in sorted(by_layer_counts)
    }
    return {
        "schema": SCHEMA,
        "rows": out_rows,
        "counts": counts,
        "by_layer": by_layer,
        "scenarios_are_hypotheses": True,
        "commercial_authorized": False,
    }
