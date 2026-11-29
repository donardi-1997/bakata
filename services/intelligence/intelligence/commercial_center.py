"""Bounded offline commercial center export; no external access or decisions."""
import argparse
from datetime import datetime, timedelta
import json
import sys

from .campaign_economics import CampaignPlan, OutcomeMix, report as campaign_report
from .commercial_action import classify
from .competitive_pricing import PricingCosts, screen
from .experiment_learning import day, fields, integer
from .experiment_portfolio import report as portfolio_report
from .matching import ReviewedLink
from .models import Observation
from .prices import Quote, ReviewedPriceContext
from .references import ref

MAX_INPUT = 2 * 1024 * 1024
MAX_OUTPUT = 262144
ACTIONS = ("suspend", "discard", "optimize", "hold", "scale")


def money(value):
    return None if value is None else str(value)


def record(cls, data):
    fields(data, cls.__dataclass_fields__)
    return cls(**data)


def pricing(raw, action):
    fields(raw, ("product_ref", "as_of", "max_age_seconds", "max_skew_seconds",
                 "costs", "tick_minor", "price_ceiling_minor", "policy_ref", "quotes", "links"))
    if raw["product_ref"] != action["product_ref"] or action["next_plan"] is None:
        raise ValueError("Pricing requires matching next plan")
    at = datetime.fromisoformat(raw["as_of"])
    if at.utcoffset() != timedelta(0) or at.date() != day(action["as_of"]):
        raise ValueError("Require matching UTC pricing date")
    integer(raw["max_age_seconds"], 1, 30*86400)
    integer(raw["max_skew_seconds"], 0, raw["max_age_seconds"])
    if not isinstance(raw["quotes"], list) or not 2 <= len(raw["quotes"]) <= 50:
        raise ValueError("Invalid quote collection")
    if not isinstance(raw["links"], list) or len(raw["links"]) > 1225:
        raise ValueError("Invalid link collection")
    quotes = []
    for item in raw["quotes"]:
        fields(item, ("observation", "context"))
        ob = item["observation"]
        fields(ob, Observation.__dataclass_fields__)
        row = Observation(**{**ob, "observed_at": datetime.fromisoformat(ob["observed_at"])})
        ctx = item["context"]
        fields(ctx, ReviewedPriceContext.__dataclass_fields__)
        if not isinstance(ctx["observation_key"], list):
            raise ValueError("Expected observation key array")
        quotes.append(Quote(row, ReviewedPriceContext(**{**ctx, "observation_key": tuple(ctx["observation_key"])})))
    links = []
    for item in raw["links"]:
        fields(item, ("left_key", "right_key", "review_ref"))
        for key in ("left_key", "right_key"):
            if not isinstance(item[key], list) or len(item[key]) != 3 or not all(isinstance(v,str) for v in item[key]):
                raise ValueError("Invalid link key")
        links.append(ReviewedLink(tuple(item["left_key"]), tuple(item["right_key"]), item["review_ref"]))
    campaign = campaign_report(action["next_plan"]["campaign"])
    costs = record(PricingCosts, raw["costs"])
    from dataclasses import asdict
    proposed = campaign["costs"]["sale_price_minor"]
    if asdict(costs.at_price(proposed)) != campaign["costs"]:
        raise ValueError("Pricing and next plan costs differ")
    result = screen(tuple(quotes), tuple(links), as_of=at,
                    max_age=timedelta(seconds=raw["max_age_seconds"]),
                    max_skew=timedelta(seconds=raw["max_skew_seconds"]), costs=costs,
                    plan=CampaignPlan(**campaign["plan"]),
                    base=OutcomeMix(**campaign["scenarios"]["base"]["mix"]),
                    stress=OutcomeMix(**campaign["scenarios"]["stress"]["mix"]),
                    tick_minor=raw["tick_minor"], price_ceiling_minor=raw["price_ceiling_minor"],
                    policy_ref=raw["policy_ref"])
    minimum = result["minimum_feasible_price_minor"]
    compatible = (minimum is not None and minimum <= proposed <= raw["price_ceiling_minor"]
                  and proposed % raw["tick_minor"] == 0
                  and result["sample_min_minor"] <= proposed <= result["sample_max_minor"])
    return {"status": result["status"], "sample_count": result["sample_count"],
            "minimum_minor": money(minimum), "sample_min_minor": money(result["sample_min_minor"]),
            "sample_max_minor": money(result["sample_max_minor"]), "proposed_compatible": compatible,
            "policy_ref": result["policy_ref"]}


def export(data):
    fields(data, ("as_of", "review_ref", "products", "portfolio"))
    day(data["as_of"])
    ref(data["review_ref"])
    products = data["products"]
    if not isinstance(products, list) or not 1 <= len(products) <= 20:
        raise ValueError("Expected 1–20 products")
    rows, plans, seen = {}, {}, {k:set() for k in ("experiment_ref","attribution_ref","evidence_ref")}
    for item in products:
        fields(item, ("action", "pricing"))
        action = item["action"]
        r = classify(action)
        key = r["product_ref"]
        if key in rows or r["as_of"] != data["as_of"]:
            raise ValueError("Duplicate product or review date mismatch")
        if action["learning"] is not None:
            for e in action["learning"]["experiments"]:
                for k in ("experiment_ref", "attribution_ref"):
                    value = e["baseline"][k]
                    if value in seen[k]:
                        raise ValueError("Cross-product duplicate experiment/attribution")
                    seen[k].add(value)
                if e["actual"] is not None:
                    value = e["actual"]["evidence_ref"]
                    if value in seen["evidence_ref"]:
                        raise ValueError("Cross-product duplicate actual evidence")
                    seen["evidence_ref"].add(value)
        p = action["next_plan"]
        plans[key] = None if p is None else p["campaign"]
        c = None if p is None else campaign_report(p["campaign"])
        o = r["observed"]
        price = None if item["pricing"] is None else pricing(item["pricing"], action)
        flags = sorted(set(r["risk_flags"] + r["evidence_gaps"] + r["performance_flags"] + r["reasons"]))
        if price is None:
            flags.append("pricing-not-supplied")
        elif not price["proposed_compatible"]:
            flags.append("proposed-price-outside-reviewed-range")
        rows[key] = {
            "product_ref": key, "action": r["recommendation"], "policy_ref": r["policy_ref"],
            "flags": sorted(set(flags)), "demand": r["demand_status"],
            "completed": o["completed_experiments"], "submitted": o["submitted_experiments"],
            "orders": o["placed_orders"], "retained": o["retained_orders"],
            "actual_net_minor": money(o["net_minor"]),
            "gross_loss_minor": money(o["gross_realized_loss_minor"]),
            "plan_orders": r["next_plan"]["placed_orders"],
            "plan_spend_minor": money(r["next_plan"]["direct_spend_minor"]),
            "plan_loss_minor": money(r["next_plan"]["worst_case_loss_minor"]),
            "plan_price_minor": None if c is None else money(c["costs"]["sale_price_minor"]),
            "base_net_floor_minor": None if c is None else money(c["scenarios"]["base"]["expected_net_test_floor_minor"]),
            "stress_net_floor_minor": None if c is None else money(c["scenarios"]["stress"]["expected_net_test_floor_minor"]),
            "pricing": price, "portfolio_status": "not-reviewed", "portfolio_reasons": [],
            "selection_conflict": False,
        }
    allocation = None
    if data["portfolio"] is not None:
        p = portfolio_report(data["portfolio"])
        for candidate in data["portfolio"]["candidates"]:
            key = candidate["product_ref"]
            if key not in rows or plans[key] is None or plans[key] != candidate["campaign"]:
                raise ValueError("Portfolio requires exactly matching reviewed product plan")
        for candidate in p["candidates"]:
            row = rows[candidate["product_ref"]]
            row["portfolio_status"] = candidate["status"]
            row["portfolio_reasons"] = candidate["reasons"]
            row["selection_conflict"] = (candidate["status"] == "selected-for-review" and
                                         (row["action"] not in ("scale","hold") or
                                          row["flags"] != ["maintain-or-reduce-proposed-volume"] and
                                          row["flags"] != ["observed-performance-and-next-plan-pass"] or
                                          row["pricing"] is None or not row["pricing"]["proposed_compatible"]))
        allocation = {"policy_ref": p["policy_ref"], "selected_count": len(p["selected_product_refs"]),
                      "direct_spend_minor": money(p["direct_spend_minor"]),
                      "loss_minor": money(p["worst_case_loss_minor"]),
                      "remaining_spend_minor": money(p["remaining_direct_spend_minor"]),
                      "remaining_loss_minor": money(p["remaining_loss_minor"])}
    ordered = sorted(rows.values(), key=lambda r: (ACTIONS.index(r["action"]),r["product_ref"]))
    return {"schema":"bakata-commercial-center-v1", "mode":"offline-review", "currency":"COP",
            "as_of":data["as_of"], "review_ref":data["review_ref"], "rows":ordered,
            "counts":{name:sum(r["action"]==name for r in ordered) for name in ACTIONS},
            "portfolio":allocation, "evidence_authenticated":False, "spend_authorized":False,
            "execution_authorized":False, "woo_mutation":False}


def encode(data):
    text = json.dumps(data, sort_keys=True, separators=(",",":"), ensure_ascii=True, allow_nan=False)
    if len(text.encode("ascii")) > MAX_OUTPUT:
        raise ValueError("Output exceeds panel contract")
    return text


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("Duplicate input key")
        out[key] = value
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT+1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Invalid input size")
        result = encode(export(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)))
    except (ValueError, TypeError, RecursionError, OverflowError):
        p.exit(1, "Commercial center blocked: review input privately.\n")
    print(result)


if __name__ == "__main__":
    main()
