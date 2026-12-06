"""Fail-closed int06-v1 screening projection for synthetic BIF evidence."""
import hashlib
import re

from .economics_contract import COST_FIELDS
from .scoring import REVIEW_CRITERIA, RUBRIC_VERSION, WEIGHTS

SCHEMA = "bakata-bif-screening-v1"
MAX_BLOCKERS = 20

_MISSING_REASONS = {
    "demand": "no-observed-demand",
    "supplier_reliability": "no-observed-supplier-history",
    "logistics": "no-verified-logistics",
    "advertising": "no-observed-advertising-data",
    "differentiation": "no-reviewed-differentiation",
    "return_risk": "no-observed-return-data",
}
_REASON_RE = re.compile(r"[a-z0-9-]{1,96}\Z")


def build_screening(economics=None, *, candidate_id=None):
    """Describe missing score inputs; synthetic scenarios never become scores."""
    if economics is not None and type(economics) is not dict:
        raise ValueError("BIF economics result required")
    if economics is not None:
        economic_id = economics.get("candidate_id")
        if economic_id is not None:
            if candidate_id is not None and candidate_id != economic_id:
                raise ValueError("BIF screening identity mismatch")
            candidate_id = economic_id
    if (type(candidate_id) is not str or not re.fullmatch(
            r"synthetic:dropify:7:[1-9][0-9]{0,29}", candidate_id)):
        raise ValueError("Synthetic BIF candidate identity required")
    missing = (list(COST_FIELDS) if economics is None else
               economics.get("missing_costs", list(COST_FIELDS)))
    if (type(missing) is not list or len(missing) > len(COST_FIELDS)
            or any(type(item) is not str or item not in COST_FIELDS for item in missing)
            or len(set(missing)) != len(missing)):
        raise ValueError("Invalid missing-cost projection")
    missing = [field for field in COST_FIELDS if field in missing]

    economic_blockers = [] if economics is None else economics.get("blockers", [])
    if (type(economic_blockers) is not list or len(economic_blockers) > MAX_BLOCKERS
            or any(type(item) is not str or not _REASON_RE.fullmatch(item)
                   for item in economic_blockers)):
        raise ValueError("Invalid BIF economic blockers")
    blockers = set(economic_blockers)
    blockers.update(("synthetic-evidence", "commercial-criteria-unreviewed"))
    if missing:
        blockers.add("unknown-costs")
    if economics is None:
        blockers.add("unknown-costs")
    blockers = sorted(blockers)
    if len(blockers) > MAX_BLOCKERS:
        raise ValueError("Too many BIF screening blockers")

    if missing:
        profitability_reason = "unknown-costs"
    elif "nonpositive-median-contribution" in blockers:
        profitability_reason = "nonpositive-median-contribution"
    elif economics is not None and economics.get("scenarios") is not None:
        profitability_reason = "synthetic-scenario-only"
    else:
        profitability_reason = "missing-economic-scenario"

    components = {}
    for criterion in REVIEW_CRITERIA:
        components[criterion] = dict(
            weight=WEIGHTS[criterion], status="missing", score=None,
            points=None, evidence_ref=None, reason=_MISSING_REASONS[criterion])
    components["profitability"] = dict(
        weight=WEIGHTS["profitability"], status="missing", score=None,
        points=None, evidence_ref=None, reason=profitability_reason)

    result = dict(
        schema=SCHEMA,
        product_ref="bif-" + hashlib.sha256(candidate_id.encode()).hexdigest()[:32],
        rubric_version=RUBRIC_VERSION,
        status="insufficient-evidence", score_bps=None, coverage_pct=0,
        missing_costs=missing, components=components, blockers=blockers,
        eligible_for_test=False, commercial_authorized=False)
    validate_screening(result)
    return result


def validate_screening(value, *, candidate_id=None):
    """Validate the invariant contract before BBA or the admin panel consumes it."""
    keys = {
        "schema", "product_ref", "rubric_version", "status", "score_bps",
        "coverage_pct", "missing_costs", "components", "blockers",
        "eligible_for_test", "commercial_authorized",
    }
    if type(value) is not dict or set(value) != keys:
        raise ValueError("Invalid BIF screening shape")
    if (value["schema"] != SCHEMA
            or type(value["product_ref"]) is not str
            or not re.fullmatch(r"bif-[0-9a-f]{32}", value["product_ref"])
            or value["rubric_version"] != RUBRIC_VERSION
            or value["status"] != "insufficient-evidence"
            or value["score_bps"] is not None
            or type(value["coverage_pct"]) is not int
            or value["coverage_pct"] != 0
            or value["eligible_for_test"] is not False
            or value["commercial_authorized"] is not False):
        raise ValueError("BIF screening must fail closed")
    if candidate_id is not None:
        expected_ref = "bif-" + hashlib.sha256(candidate_id.encode()).hexdigest()[:32]
        if value["product_ref"] != expected_ref:
            raise ValueError("BIF screening candidate mismatch")

    missing = value["missing_costs"]
    if (type(missing) is not list or len(missing) > len(COST_FIELDS)
            or any(type(item) is not str or item not in COST_FIELDS for item in missing)
            or missing != [field for field in COST_FIELDS if field in missing]):
        raise ValueError("Invalid BIF screening missing costs")

    blockers = value["blockers"]
    if (type(blockers) is not list or not 2 <= len(blockers) <= MAX_BLOCKERS
            or any(type(item) is not str or not _REASON_RE.fullmatch(item)
                   for item in blockers)
            or blockers != sorted(set(blockers))
            or not {"synthetic-evidence", "commercial-criteria-unreviewed"}.issubset(blockers)
            or (missing and "unknown-costs" not in blockers)
            or (not missing and "unknown-costs" in blockers)):
        raise ValueError("Invalid BIF screening blockers")

    expected_criteria = tuple(WEIGHTS)
    components = value["components"]
    if type(components) is not dict or set(components) != set(expected_criteria):
        raise ValueError("Invalid BIF screening components")
    for criterion in expected_criteria:
        component = components[criterion]
        if (type(component) is not dict or set(component) != {
                "weight", "status", "score", "points", "evidence_ref", "reason"}):
            raise ValueError("Invalid BIF screening component")
        if (type(component["weight"]) is not int
                or component["weight"] != WEIGHTS[criterion]
                or component["status"] != "missing"
                or component["score"] is not None
                or component["points"] is not None
                or component["evidence_ref"] is not None
                or type(component["reason"]) is not str):
            raise ValueError("BIF screening component contains an unsupported score")
        if criterion == "profitability":
            allowed = {
                "unknown-costs", "nonpositive-median-contribution",
                "synthetic-scenario-only", "missing-economic-scenario",
            }
            if (component["reason"] not in allowed
                    or (missing and component["reason"] != "unknown-costs")
                    or (not missing and component["reason"] == "unknown-costs")
                    or ("nonpositive-median-contribution" in blockers
                        and not missing
                        and component["reason"] != "nonpositive-median-contribution")
                    or (component["reason"] == "nonpositive-median-contribution"
                        and "nonpositive-median-contribution" not in blockers)):
                raise ValueError("Invalid profitability screening reason")
        elif component["reason"] != _MISSING_REASONS[criterion]:
            raise ValueError("Invalid commercial screening reason")
    return value
