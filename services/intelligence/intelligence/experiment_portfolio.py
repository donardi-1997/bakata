"""Offline experimental portfolio planning from explicit IC-01 scenarios."""
import argparse
from collections import Counter
from dataclasses import dataclass, asdict
from fractions import Fraction
import json
import re
import sys

from .campaign_economics import BPS, MAX_MINOR, report as campaign_report

VERSION = "experiment-portfolio-v1"
MAX_CANDIDATES = 100
MAX_INPUT = 262144


def fields(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ValueError("Unexpected or missing fields")


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")


def reference(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", value):
        raise ValueError("Invalid opaque reference")


@dataclass(frozen=True, slots=True)
class Policy:
    available_direct_spend_minor: int
    available_loss_minor: int
    max_supplier_loss_minor: int
    max_products: int
    max_per_supplier: int
    max_per_category: int
    min_score_bps: int

    def __post_init__(self):
        for x in (self.available_direct_spend_minor, self.available_loss_minor, self.max_supplier_loss_minor):
            integer(x, 0, MAX_MINOR)
        for x in (self.max_products, self.max_per_supplier, self.max_per_category):
            integer(x, 1, MAX_CANDIDATES)
        integer(self.min_score_bps, 1, BPS)


def candidate(raw, policy):
    fields(raw, ("product_ref", "supplier_ref", "category_ref", "score_bps", "score_ref", "campaign"))
    for name in ("product_ref", "supplier_ref", "category_ref"):
        reference(raw[name])
    score, score_ref = raw["score_bps"], raw["score_ref"]
    if score is None:
        if score_ref is not None:
            raise ValueError("Missing score must have no reference")
    else:
        integer(score, 0, BPS)
        reference(score_ref)
    campaign = campaign_report(raw["campaign"])
    base, stress = (campaign["scenarios"][name] for name in ("base", "stress"))
    reasons = []
    if score is None:
        reasons.append("missing-score")
    elif score < policy.min_score_bps:
        reasons.append("below-score-threshold")
    for name, result in (("base", base), ("stress", stress)):
        reasons.extend(name + ":" + reason for reason in result["reasons"])
    return {
        **{key: raw[key] for key in ("product_ref", "supplier_ref", "category_ref", "score_bps", "score_ref")},
        "assumption_ref": campaign["assumption_ref"],
        "campaign": campaign,
        "direct_spend_minor": base["planned_ad_spend_minor"] + campaign["plan"]["fixed_test_cost_minor"],
        "loss_minor": max(base["worst_case_test_loss_minor"], stress["worst_case_test_loss_minor"]),
        "base_net_numerator": base["expected_net_test_numerator"],
        "stress_net_numerator": stress["expected_net_test_numerator"],
        "reasons": reasons,
    }


def rank_key(row):
    loss = row["loss_minor"]
    profit = row["stress_net_numerator"]
    return (-row["score_bps"], loss != 0, -Fraction(profit, loss or 1), -profit, row["product_ref"])


def report(data):
    fields(data, ("currency", "policy_ref", "policy", "candidates"))
    if data["currency"] != "COP":
        raise ValueError("Only COP minor units supported")
    reference(data["policy_ref"])
    fields(data["policy"], Policy.__dataclass_fields__)
    policy = Policy(**data["policy"])
    raw = data["candidates"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CANDIDATES:
        raise ValueError("Expected bounded candidate list")
    rows = [candidate(item, policy) for item in raw]
    if len({r["product_ref"] for r in rows}) != len(rows):
        raise ValueError("Duplicate product identity")
    eligible = sorted((r for r in rows if not r["reasons"]), key=rank_key)
    blocked = sorted((r for r in rows if r["reasons"]), key=lambda r: r["product_ref"])
    selected = []
    spend = loss = base_net = stress_net = 0
    supplier_count, category_count, supplier_loss = Counter(), Counter(), Counter()
    for row in eligible:
        s, c = row["supplier_ref"], row["category_ref"]
        reasons = row["reasons"]
        if len(selected) >= policy.max_products:
            reasons.append("product-count-cap")
        if spend + row["direct_spend_minor"] > policy.available_direct_spend_minor:
            reasons.append("direct-spend-cap")
        if loss + row["loss_minor"] > policy.available_loss_minor:
            reasons.append("portfolio-loss-cap")
        if supplier_count[s] >= policy.max_per_supplier:
            reasons.append("supplier-count-cap")
        if category_count[c] >= policy.max_per_category:
            reasons.append("category-count-cap")
        if supplier_loss[s] + row["loss_minor"] > policy.max_supplier_loss_minor:
            reasons.append("supplier-loss-cap")
        if reasons:
            row["status"] = "not-selected-by-policy"
            continue
        row["status"] = "selected-for-review"
        selected.append(row["product_ref"])
        spend += row["direct_spend_minor"]
        loss += row["loss_minor"]
        base_net += row["base_net_numerator"]
        stress_net += row["stress_net_numerator"]
        supplier_count[s] += 1
        category_count[c] += 1
        supplier_loss[s] += row["loss_minor"]
    for row in blocked:
        row["status"] = "blocked-by-inputs"
    return {
        "version": VERSION, "currency": "COP", "policy_ref": data["policy_ref"],
        "policy": asdict(policy), "expectation_denominator": BPS,
        "selected_product_refs": selected, "candidates": eligible + blocked,
        "direct_spend_minor": spend, "worst_case_loss_minor": loss,
        "remaining_direct_spend_minor": policy.available_direct_spend_minor - spend,
        "remaining_loss_minor": policy.available_loss_minor - loss,
        "base_net_numerator": base_net, "stress_net_numerator": stress_net,
        "supplier_counts": dict(sorted(supplier_count.items())),
        "supplier_loss_minor": dict(sorted(supplier_loss.items())),
        "category_counts": dict(sorted(category_count.items())),
        "status": "portfolio-review-ready" if selected else "no-selection",
        "evidence_validated": False, "spend_authorized": False, "woo_mutation": False,
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate input key")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Invalid input size")
        result = report(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object))
    except (ValueError, TypeError, RecursionError):
        parser.exit(1, "Portfolio simulation blocked: review input contract privately.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
