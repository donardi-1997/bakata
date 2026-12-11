"""Versioned, explainable commercial-candidate policy.

Deterministic only. A candidate is never an authorized recommendation nor an
approved product: those remain separate states owned by other contracts.
Missing data produces uncertainty or a blocker, never an invented value.
"""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from .bif_filter import BLOCK_FLAGS, KNOWN_FLAGS
from .economics_contract import break_even_price
from .scoring import MAX_MINOR, UnitEconomics

SCHEMA = "bakata-recommendation-policy-v1"
RESULT_SCHEMA = "bakata-commercial-candidate-v1"
REPORT_SCHEMA = "bakata-recommendation-report-v1"
REPORT_NAME = "recommendation-report.json"
REPORT_MAX_BYTES = 256*1024
MAX_REPORT_CANDIDATES = 20
STATES = ("ranked", "uncertain", "blocked")
DIMENSIONS = ("profitability", "demand", "competition", "supplier", "logistics", "advertising")
DEFAULT_WEIGHTS = {"profitability": 3000, "demand": 2500, "competition": 1500,
                   "supplier": 1500, "logistics": 1000, "advertising": 500}
DEFAULT_BANDS = (
    {"min": 85, "max": 100, "label": "priority-candidate"},
    {"min": 70, "max": 84, "label": "validation-candidate"},
    {"min": 55, "max": 69, "label": "further-research"},
    {"min": 40, "max": 54, "label": "low-priority"},
    {"min": 0, "max": 39, "label": "discard"},
)
DEFAULT_REQUIREMENTS = {"max_age_seconds": 86400, "min_margin_bps": 0,
                        "require_safety": True, "require_quality": True,
                        "require_stock": True, "require_traceability": True,
                        "require_profitability": True, "require_freshness": True}
DEFAULT_SENSITIVITY = {"returns_delta_bps": 500, "supplier_cost_delta_bps": 1000,
                       "ad_cost_delta_bps": 2000}
DEFAULT_POLICY = {"schema": SCHEMA, "version": "rec-policy-2026-12-09-v1",
                  "weights": DEFAULT_WEIGHTS, "bands": DEFAULT_BANDS,
                  "requirements": DEFAULT_REQUIREMENTS, "sensitivity": DEFAULT_SENSITIVITY}
POLICY_FIELDS = ("schema", "version", "weights", "bands", "requirements", "sensitivity")
REQUIREMENT_FIELDS = tuple(DEFAULT_REQUIREMENTS)
SENSITIVITY_FIELDS = tuple(DEFAULT_SENSITIVITY)
REF = re.compile(r"[A-Za-z0-9._-]{1,128}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(policy_value):
    return hashlib.sha256(canonical(policy_value)).hexdigest()


def _ref(value):
    return isinstance(value, str) and REF.fullmatch(value) is not None


def policy(data=DEFAULT_POLICY):
    """Validate a versioned policy; no implicit approval is attached."""
    if not isinstance(data, dict) or set(data) != set(POLICY_FIELDS) or data.get("schema") != SCHEMA:
        raise ValueError("Unexpected recommendation policy")
    if not _ref(data["version"]):
        raise ValueError("Policy version required")
    weights = data["weights"]
    if (not isinstance(weights, dict) or set(weights) != set(DIMENSIONS)
            or any(type(value) is not int or not 0 <= value <= 10000 for value in weights.values())
            or sum(weights.values()) != 10000):
        raise ValueError("Weights must be integer basis points summing to 10000")
    bands = data["bands"]
    if not isinstance(bands, (list, tuple)) or len(bands) != len(DEFAULT_BANDS):
        raise ValueError("Exact bands required")
    expected_max = 100
    for band, default in zip(bands, DEFAULT_BANDS):
        if (not isinstance(band, dict) or set(band) != {"min", "max", "label"}
                or band.get("max") != expected_max or type(band.get("min")) is not int
                or not 0 <= band["min"] <= band["max"]
                or band.get("label") != default["label"]):
            raise ValueError("Contiguous exact bands required")
        expected_max = band["min"] - 1
    if expected_max != -1:
        raise ValueError("Bands must cover 0-100")
    requirements = data["requirements"]
    if not isinstance(requirements, dict) or set(requirements) != set(REQUIREMENT_FIELDS):
        raise ValueError("Unexpected policy requirements")
    if (type(requirements["max_age_seconds"]) is not int
            or not 1 <= requirements["max_age_seconds"] <= 30*86400
            or type(requirements["min_margin_bps"]) is not int
            or not 0 <= requirements["min_margin_bps"] <= 10000
            or any(type(requirements[name]) is not bool for name in REQUIREMENT_FIELDS
                   if name.startswith("require_"))):
        raise ValueError("Invalid policy requirement")
    sensitivity = data["sensitivity"]
    if (not isinstance(sensitivity, dict) or set(sensitivity) != set(SENSITIVITY_FIELDS)
            or any(type(value) is not int or not 0 <= value <= 5000
                   for value in sensitivity.values())):
        raise ValueError("Invalid sensitivity bounds")
    return data


@dataclass(frozen=True, slots=True)
class Evidence:
    product_ref: str
    observed_at: int
    traceability_ref: str | None
    safety_blocked: bool | None
    quality_flags: tuple[str, ...]
    stock_reported: int | None
    sale_price_minor: int | None
    supplier_cost_minor: int | None
    shipping_minor: int | None
    fixed_fee_minor: int | None
    return_reserve_minor: int | None
    other_cost_minor: int | None
    variable_deduction_bps: int | None
    ad_cost_minor: int | None
    demand_score: int | None
    competition_score: int | None
    supplier_score: int | None
    logistics_score: int | None
    advertising_score: int | None

    def __post_init__(self):
        if not _ref(self.product_ref) or (self.traceability_ref is not None
                                          and not _ref(self.traceability_ref)):
            raise ValueError("Invalid evidence reference")
        if type(self.observed_at) is not int or not 0 < self.observed_at < 4102444800:
            raise ValueError("Invalid observation time")
        if self.safety_blocked is not None and type(self.safety_blocked) is not bool:
            raise ValueError("Invalid safety state")
        if (not isinstance(self.quality_flags, tuple) or len(self.quality_flags) > 32
                or len(set(self.quality_flags)) != len(self.quality_flags)
                or any(not _ref(flag) for flag in self.quality_flags)):
            raise ValueError("Invalid quality flags")
        if self.stock_reported is not None and (type(self.stock_reported) is not int
                                                or not 0 <= self.stock_reported <= 1000000):
            raise ValueError("Invalid reported stock")
        for value in (self.sale_price_minor, self.supplier_cost_minor, self.shipping_minor,
                      self.fixed_fee_minor, self.return_reserve_minor, self.other_cost_minor,
                      self.ad_cost_minor):
            if value is not None and (type(value) is not int or not 0 <= value <= MAX_MINOR):
                raise ValueError("Invalid minor-unit amount")
        if self.sale_price_minor is not None and self.sale_price_minor <= 0:
            raise ValueError("Positive sale price required")
        if (self.variable_deduction_bps is not None and (type(self.variable_deduction_bps) is not int
                or not 0 <= self.variable_deduction_bps <= 10000)):
            raise ValueError("Invalid variable deduction")
        for value in (self.demand_score, self.competition_score, self.supplier_score,
                      self.logistics_score, self.advertising_score):
            if value is not None and (type(value) is not int or not 0 <= value <= 100):
                raise ValueError("Invalid dimension score")

    def score(self, dimension):
        return {"demand": self.demand_score, "competition": self.competition_score,
                "supplier": self.supplier_score, "logistics": self.logistics_score,
                "advertising": self.advertising_score}[dimension]


def _unit(evidence, *, supplier_extra=0, return_extra=0):
    return UnitEconomics(
        ("recommendation-policy", evidence.product_ref, str(evidence.observed_at)),
        "policy-sensitivity", datetime.fromtimestamp(evidence.observed_at, timezone.utc),
        "COP", evidence.sale_price_minor,
        None if evidence.supplier_cost_minor is None else evidence.supplier_cost_minor+supplier_extra,
        evidence.shipping_minor, evidence.fixed_fee_minor,
        None if evidence.return_reserve_minor is None else evidence.return_reserve_minor+return_extra,
        evidence.other_cost_minor, evidence.variable_deduction_bps)


def _margin_bps(contribution, sale):
    return contribution*10000//sale


def evaluate(evidence, policy_value=DEFAULT_POLICY, *, now):
    """Explainable candidate; never an authorized or publishable decision."""
    if type(evidence) is not Evidence:
        raise ValueError("Exact evidence contract required")
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    reviewed = policy(policy_value)
    requirements = reviewed["requirements"]
    weights = reviewed["weights"]
    blockers, missing = [], []

    if evidence.observed_at > now:
        blockers.append("future-observation")
    elif now-evidence.observed_at > requirements["max_age_seconds"]:
        blockers.append("stale-observation")
    if requirements["require_safety"]:
        if evidence.safety_blocked is None:
            missing.append("safety")
        elif evidence.safety_blocked:
            blockers.append("safety-blocked")
    if requirements["require_quality"]:
        for flag in evidence.quality_flags:
            if flag in BLOCK_FLAGS or flag not in KNOWN_FLAGS:
                blockers.append("quality-"+flag)
    if requirements["require_stock"]:
        if evidence.stock_reported is None:
            blockers.append("stock-unknown")
        elif evidence.stock_reported <= 0:
            blockers.append("stock-not-positive")
    if requirements["require_traceability"] and evidence.traceability_ref is None:
        blockers.append("traceability-missing")

    margin_bps = contribution = before_ads = None
    economics = {"currency": "COP", "unit": "minor-100-per-peso",
                 "supplier_cost_verified": False, "availability_verified": False}
    inputs = (evidence.sale_price_minor, evidence.supplier_cost_minor, evidence.shipping_minor,
              evidence.fixed_fee_minor, evidence.return_reserve_minor, evidence.other_cost_minor,
              evidence.variable_deduction_bps, evidence.ad_cost_minor)
    if any(value is None for value in inputs):
        if requirements["require_profitability"]:
            blockers.append("profitability-inputs-missing")
        missing.extend(name for name, value in zip(
            ("sale_price", "supplier_cost", "shipping", "fixed_fee", "return_reserve",
             "other_cost", "variable_deduction", "ad_cost"), inputs) if value is None)
    else:
        unit = _unit(evidence)
        before_ads = unit.contribution_minor
        contribution = unit.loaded_contribution_minor(evidence.ad_cost_minor)
        margin_bps = _margin_bps(contribution, evidence.sale_price_minor)
        fixed = (evidence.supplier_cost_minor+evidence.shipping_minor+evidence.fixed_fee_minor
                 +evidence.return_reserve_minor+evidence.other_cost_minor+evidence.ad_cost_minor)
        economics.update({
            "sale_price_minor": evidence.sale_price_minor,
            "supplier_cost_minor": evidence.supplier_cost_minor,
            "shipping_minor": evidence.shipping_minor,
            "fixed_fee_minor": evidence.fixed_fee_minor,
            "return_reserve_minor": evidence.return_reserve_minor,
            "other_cost_minor": evidence.other_cost_minor,
            "variable_deduction_bps": evidence.variable_deduction_bps,
            "ad_cost_minor": evidence.ad_cost_minor,
            "contribution_before_ads_minor": before_ads,
            "loaded_contribution_minor": contribution,
            "margin_bps": margin_bps,
            "margin_pct": str(unit.loaded_margin_pct(evidence.ad_cost_minor)),
            "max_cpa_minor": max(before_ads, 0),
            "break_even_price_minor": break_even_price(fixed, evidence.variable_deduction_bps),
        })
        if requirements["require_profitability"]:
            if contribution <= 0:
                blockers.append("nonpositive-contribution")
            elif margin_bps < requirements["min_margin_bps"]:
                blockers.append("margin-below-policy")

    dimensions = []
    profitability = (None if contribution is None or contribution <= 0
                     else min(100, margin_bps*100//3000))
    for dimension in DIMENSIONS:
        score = profitability if dimension == "profitability" else evidence.score(dimension)
        if dimension == "profitability" and contribution is not None and contribution <= 0:
            reason = "nonpositive-contribution"
        elif score is None:
            reason = "missing-evidence"
        elif dimension == "profitability":
            reason = "margin-bps:"+str(margin_bps)
        else:
            reason = "reviewed-dimension-score"
        dimensions.append({"dimension": dimension, "score": score,
                           "weight_bps": weights[dimension],
                           "points_bps": None if score is None else score*weights[dimension],
                           "reason": reason})
        if score is None and dimension != "profitability":
            missing.append(dimension)

    total = band = None
    state = "blocked" if blockers else "uncertain" if missing else "ranked"
    if state == "ranked":
        total = min(100, (sum(item["points_bps"] for item in dimensions)+5000)//10000)
        for item in reviewed["bands"]:
            if item["min"] <= total <= item["max"]:
                band = item["label"]
                break
        if band is None:
            raise ValueError("Score outside policy bands")

    sensitivity = None
    if contribution is not None:
        bounds = reviewed["sensitivity"]
        sale = evidence.sale_price_minor
        returns_extra = sale*bounds["returns_delta_bps"]//10000
        supplier_extra = evidence.supplier_cost_minor*bounds["supplier_cost_delta_bps"]//10000
        ad_extra = evidence.ad_cost_minor*bounds["ad_cost_delta_bps"]//10000
        sensitivity = {
            "base_loaded_contribution_minor": contribution,
            "returns_delta_bps": bounds["returns_delta_bps"],
            "returns_return_reserve_extra_minor": returns_extra,
            "returns_loaded_contribution_minor":
                _unit(evidence, return_extra=returns_extra).loaded_contribution_minor(evidence.ad_cost_minor),
            "supplier_cost_delta_bps": bounds["supplier_cost_delta_bps"],
            "supplier_cost_extra_minor": supplier_extra,
            "supplier_loaded_contribution_minor":
                _unit(evidence, supplier_extra=supplier_extra).loaded_contribution_minor(evidence.ad_cost_minor),
            "ad_cost_delta_bps": bounds["ad_cost_delta_bps"],
            "ad_cost_extra_minor": ad_extra,
            "ad_loaded_contribution_minor":
                _unit(evidence).loaded_contribution_minor(evidence.ad_cost_minor+ad_extra),
        }

    return {"schema": RESULT_SCHEMA, "kind": "commercial-candidate",
            "policy_version": reviewed["version"], "policy_sha256": digest(reviewed),
            "product_ref": evidence.product_ref, "observed_at": evidence.observed_at,
            "as_of": now, "state": state, "band": band, "total": total,
            "dimensions": dimensions, "blockers": sorted(set(blockers)),
            "missing": sorted(set(missing)), "economics": economics,
            "sensitivity": sensitivity,
            "authorized_recommendation": False, "approved_for_publication": False,
            "commercial_authorized": False, "coverage_verified": False}


RESULT_FIELDS = ("schema", "kind", "policy_version", "policy_sha256", "product_ref",
                 "observed_at", "as_of", "state", "band", "total", "dimensions",
                 "blockers", "missing", "economics", "sensitivity",
                 "authorized_recommendation", "approved_for_publication",
                 "commercial_authorized", "coverage_verified")


def _valid_result(result, reviewed, now):
    """Reject fabricated authorization or results from another snapshot."""
    if not isinstance(result, dict) or set(result) != set(RESULT_FIELDS):
        raise ValueError("Unexpected candidate result")
    if (result["schema"] != RESULT_SCHEMA or result["kind"] != "commercial-candidate"
            or result["policy_sha256"] != digest(reviewed) or result["as_of"] != now
            or result["policy_version"] != reviewed["version"]):
        raise ValueError("Candidate does not belong to this policy snapshot")
    if (result["state"] not in STATES
            or (result["state"] == "ranked") != (result["total"] is not None)
            or (result["total"] is not None
                and (type(result["total"]) is not int or not 0 <= result["total"] <= 100))
            or (result["band"] is None) != (result["total"] is None)
            or (result["band"] is not None
                and result["band"] not in {band["label"] for band in reviewed["bands"]})
            or any(result[name] is not False for name in
                   ("authorized_recommendation", "approved_for_publication",
                    "commercial_authorized", "coverage_verified"))
            or not isinstance(result["economics"], dict)
            or result["economics"].get("currency") != "COP"
            or not isinstance(result["dimensions"], list)
            or [item.get("dimension") for item in result["dimensions"]] != list(DIMENSIONS)
            or not isinstance(result["blockers"], list) or not isinstance(result["missing"], list)):
        raise ValueError("Inconsistent or authorizing candidate result")
    return result


def report(results, policy_value=DEFAULT_POLICY, *, now):
    """Immutable bounded report; every row is revalidated before publication."""
    reviewed = policy(policy_value)
    if (not isinstance(results, (list, tuple)) or not 1 <= len(results) <= MAX_REPORT_CANDIDATES):
        raise ValueError("Bounded candidate results required")
    rows = [_valid_result(result, reviewed, now) for result in results]
    states = {name: sum(1 for row in rows if row["state"] == name) for name in STATES}
    bands = {band["label"]: sum(1 for row in rows if row["band"] == band["label"])
             for band in reviewed["bands"]}
    bands["unclassified"] = sum(1 for row in rows if row["band"] is None)
    return {"schema": REPORT_SCHEMA, "as_of": now, "policy_version": reviewed["version"],
            "policy_sha256": digest(reviewed), "candidates": rows,
            "counts": {"states": states, "bands": bands},
            "coverage_verified": False, "commercial_authorized": False}


INPUTS_SCHEMA = "bakata-candidate-inputs-v1"
INPUT_FIELDS = ("sale_price_minor", "supplier_cost_minor", "shipping_minor",
                "fixed_fee_minor", "return_reserve_minor", "other_cost_minor",
                "variable_deduction_bps", "ad_cost_minor", "demand_score",
                "competition_score", "supplier_score", "logistics_score",
                "advertising_score", "safety_blocked", "traceability_ref")


def reviewed_inputs(value):
    """Operator-supplied evidence; absent fields stay unknown, never zero."""
    if (not isinstance(value, dict) or set(value) != {"schema", "products"}
            or value["schema"] != INPUTS_SCHEMA
            or not isinstance(value["products"], list) or len(value["products"]) > 1000):
        raise ValueError("Unexpected candidate inputs")
    result = {}
    for item in value["products"]:
        if (not isinstance(item, dict) or "product_ref" not in item
                or not set(item) <= {"product_ref", *INPUT_FIELDS}
                or not _ref(item["product_ref"]) or item["product_ref"] in result):
            raise ValueError("Invalid candidate input")
        result[item["product_ref"]] = {key: value for key, value in item.items()
                                       if key != "product_ref"}
    return result


def from_bridge(path, store, *, now, inputs=None, limit=20, offset=0):
    """Evaluate a bounded bridge page; reviewed inputs are optional per product."""
    from .bif_catalog import bridge_candidates
    supplied = reviewed_inputs(inputs) if inputs is not None else {}
    rows = bridge_candidates(path, store, now=now, limit=limit, offset=offset)
    known = {row.candidate_id for row in rows}
    if set(supplied) - known:
        raise ValueError("Inputs name products outside this page")
    results = []
    for row in rows:
        extra = supplied.get(row.candidate_id, {})
        results.append(evaluate(Evidence(
            product_ref=row.candidate_id, observed_at=row.last_seen,
            traceability_ref=extra.get("traceability_ref", row.page_sha256),
            safety_blocked=extra.get("safety_blocked"),
            quality_flags=row.quality_flags, stock_reported=row.stock_reported,
            sale_price_minor=extra.get("sale_price_minor"),
            supplier_cost_minor=extra.get("supplier_cost_minor"),
            shipping_minor=extra.get("shipping_minor"),
            fixed_fee_minor=extra.get("fixed_fee_minor"),
            return_reserve_minor=extra.get("return_reserve_minor"),
            other_cost_minor=extra.get("other_cost_minor"),
            variable_deduction_bps=extra.get("variable_deduction_bps"),
            ad_cost_minor=extra.get("ad_cost_minor"),
            demand_score=extra.get("demand_score"),
            competition_score=extra.get("competition_score"),
            supplier_score=extra.get("supplier_score"),
            logistics_score=extra.get("logistics_score"),
            advertising_score=extra.get("advertising_score")), now=now))
    return results


def inputs_template(path, store, *, now, limit=20, offset=0):
    """Empty reviewed-inputs document naming a bounded bridge page.

    Only product references are emitted: no price, cost or score is invented.
    """
    from .bif_catalog import bridge_candidates
    rows = bridge_candidates(path, store, now=now, limit=limit, offset=offset)
    return {"schema": INPUTS_SCHEMA,
            "products": [{"product_ref": row.candidate_id} for row in rows]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--template", action="store_true",
                        help="Print an empty reviewed-inputs document for this page")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    now = int(time.time())
    if args.template:
        print(json.dumps(inputs_template(args.bridge, args.store, now=now,
                                        limit=args.limit, offset=args.offset),
                         sort_keys=True))
        return
    if args.directory is None:
        parser.error("--directory required unless --template")
    inputs = None
    if args.inputs is not None:
        inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
    results = from_bridge(args.bridge, args.store, now=now, inputs=inputs,
                          limit=args.limit, offset=args.offset)
    value = report(results, now=now)
    print(json.dumps(publish(value, args.directory, now=now), sort_keys=True))


def publish(value, directory, *, now):
    """Atomic private publication; never rolls back or swaps policy scope."""
    if (not isinstance(value, dict) or value.get("schema") != REPORT_SCHEMA
            or type(now) is not int or value.get("as_of") != now):
        raise ValueError("Exact report snapshot required")
    raw = canonical(value)
    if not 0 < len(raw) <= REPORT_MAX_BYTES:
        raise ValueError("Report size exceeded")
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute private view directory required")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = tmp = None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe report directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=fd)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            prior = os.open(REPORT_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            with os.fdopen(prior, "rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if not 0 < size <= REPORT_MAX_BYTES:
                    raise ValueError("Invalid previous report")
                old = json.loads(stream.read(REPORT_MAX_BYTES+1))
            if (old.get("schema") != REPORT_SCHEMA or old["as_of"] > now
                    or (old["as_of"] == now and old["policy_sha256"] != value["policy_sha256"])):
                raise ValueError("Report would roll back or change policy scope")
        tmp = ".report-" + secrets.token_hex(16)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        os.replace(tmp, REPORT_NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        os.fsync(fd)
        return {"status": "published", "as_of": now, "policy_sha256": value["policy_sha256"]}
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(fd)


if __name__ == "__main__":
    main()
