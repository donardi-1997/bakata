"""Offline, explainable commercial action proposals. Never authorize spending."""
import argparse
from dataclasses import asdict, dataclass
from datetime import timedelta
from fractions import Fraction
import json
import sys

from .campaign_economics import BPS, MAX_MINOR, report as campaign_report
from .demand_trends import DEMAND_METRICS, report as demand_report
from .experiment_learning import fields, integer, day, rational, report as learning_report
from .references import ref

VERSION = "commercial-action-v1"
MAX_INPUT = 1048576


@dataclass(frozen=True, slots=True)
class Policy:
    min_completed: int
    min_placed_orders: int
    min_retained_bps: int
    min_realized_margin_bps: int
    max_history_age_days: int
    max_plan_age_days: int
    max_demand_lag_weeks: int
    max_gross_realized_loss_minor: int
    available_direct_spend_minor: int
    available_loss_minor: int
    min_failed_experiments_to_discard: int
    max_scale_growth_bps: int
    required_demand_metric: str

    def __post_init__(self):
        integer(self.min_completed, 2, 100)
        integer(self.min_placed_orders, 1, 10000000)
        integer(self.min_retained_bps, 1, BPS)
        integer(self.min_realized_margin_bps, 1, BPS)
        integer(self.max_history_age_days, 1, 365)
        integer(self.max_plan_age_days, 0, 30)
        integer(self.max_demand_lag_weeks, 0, 4)
        for value in (self.max_gross_realized_loss_minor, self.available_direct_spend_minor,
                      self.available_loss_minor):
            integer(value, 0, MAX_MINOR)
        integer(self.min_failed_experiments_to_discard, 2, 100)
        integer(self.max_scale_growth_bps, 1, BPS)
        if self.required_demand_metric not in DEMAND_METRICS:
            raise ValueError("Explicit supported demand metric required")


def classify(data):
    fields(data, ("currency", "product_ref", "as_of", "policy_ref", "policy",
                  "operations", "learning", "demand", "next_plan"))
    if data["currency"] != "COP":
        raise ValueError("Only COP minor units supported")
    product = ref(data["product_ref"])
    ref(data["policy_ref"])
    now = day(data["as_of"])
    fields(data["policy"], Policy.__dataclass_fields__)
    policy = Policy(**data["policy"])
    ops = data["operations"]
    fields(ops, ("evidence_ref", "reviewed_on", "status"))
    ref(ops["evidence_ref"])
    op_day = day(ops["reviewed_on"])
    if op_day > now or ops["status"] not in ("clear", "blocked", "unknown"):
        raise ValueError("Invalid operations review")
    history = None if data["learning"] is None else learning_report(data["learning"])
    demand = None if data["demand"] is None else demand_report(data["demand"])
    if history is not None:
        if history["as_of"] != data["as_of"] or any(x["product_ref"] != product for x in history["experiments"]):
            raise ValueError("Learning identity or review date mismatch")
        ordered = sorted(history["experiments"], key=lambda x: (x["starts_on"], x["experiment_ref"]))
        if any(left["ends_on"] > right["starts_on"] for left, right in zip(ordered, ordered[1:])):
            raise ValueError("Overlapping experiment windows require separate reconciliation")
    else:
        ordered = []
    if demand is not None and (demand["product_ref"] != product or demand["as_of"] != data["as_of"]):
        raise ValueError("Demand identity or review date mismatch")
    proposal = data["next_plan"]
    campaign = None
    if proposal is not None:
        fields(proposal, ("product_ref", "reviewed_on", "campaign"))
        if proposal["product_ref"] != product or day(proposal["reviewed_on"]) > now:
            raise ValueError("Plan identity or review date mismatch")
        campaign = campaign_report(proposal["campaign"])

    complete = [x for x in ordered if x["actual"] is not None]
    gross_loss = sum(max(0, -x["comparison"]["actual_net_minor"]) for x in complete)
    net = sum(x["comparison"]["actual_net_minor"] for x in complete)
    orders = sum(x["actual"]["placed_orders"] for x in complete)
    retained = sum(x["actual"]["retained_orders"] for x in complete)
    revenue = sum(x["actual"]["retained_revenue_minor"] for x in complete)
    spend = sum(x["actual"]["ad_spend_minor"] for x in complete)
    failed = sum(x["comparison"]["actual_net_minor"] < 0 for x in complete)
    current_history = bool(ordered) and all(
        0 <= (now-day(x["ends_on"])).days <= policy.max_history_age_days for x in ordered)
    enough = (history is not None and history["status"] == "descriptive-review-ready"
              and len(complete) >= policy.min_completed and len(complete) == len(ordered)
              and current_history and orders >= policy.min_placed_orders)
    # Observed losses are cumulative across every supplied experiment, not netted
    # against profitable experiments or ignored just because an experiment is old.
    risk = []
    if ops["status"] == "blocked":
        risk.append("operational-block")
    if any(x["comparison"]["realized_loss_cap_exceeded"] for x in complete):
        risk.append("historical-experiment-loss-cap-exceeded")
    if gross_loss > policy.max_gross_realized_loss_minor:
        risk.append("gross-realized-loss-cap-exceeded")
    plan_spend = plan_loss = plan_orders = None
    if campaign is not None:
        plan = campaign["plan"]
        plan_orders = plan["placed_orders"]
        base = campaign["scenarios"]["base"]
        stress = campaign["scenarios"]["stress"]
        plan_spend = base["planned_ad_spend_minor"] + plan["fixed_test_cost_minor"]
        plan_loss = max(base["worst_case_test_loss_minor"], stress["worst_case_test_loss_minor"])
        if plan_spend > policy.available_direct_spend_minor:
            risk.append("next-plan-direct-spend-cap-exceeded")
        if plan_loss > policy.available_loss_minor:
            risk.append("next-plan-loss-cap-exceeded")
        if any("declared-loss-cap-exceeded" in x["reasons"] for x in (base, stress)):
            risk.append("next-plan-own-loss-cap-exceeded")

    gaps = []
    if ops["status"] != "clear" or (now-op_day).days > policy.max_plan_age_days:
        gaps.append("operations-not-currently-clear")
    if not enough:
        gaps.append("insufficient-current-reconciled-history")
    if campaign is None or (now-day(proposal["reviewed_on"])).days > policy.max_plan_age_days:
        gaps.append("missing-or-stale-next-plan")
    required = None
    demand_current = False
    if demand is not None:
        latest = now-timedelta(days=now.weekday())
        demand_current = (latest-day(demand["window_end"])).days <= 7*policy.max_demand_lag_weeks
        required = demand["demand_signals"].get(policy.required_demand_metric, {}).get("status")
    if not demand_current or required not in ("corroborated-rising", "corroborated-stable", "corroborated-falling", "mixed"):
        gaps.append("insufficient-current-demand")

    performance = []
    if net <= 0:
        performance.append("nonpositive-realized-net")
    if not revenue or net*BPS < revenue*policy.min_realized_margin_bps:
        performance.append("below-realized-margin")
    if not orders or retained*BPS < orders*policy.min_retained_bps:
        performance.append("below-retained-rate")
    if any(x["comparison"]["below_planned_stress"] for x in complete):
        performance.append("experiment-below-planned-stress")
    if campaign is not None:
        if campaign["status"] != "scenario-review-ready":
            performance.append("next-plan-not-review-ready")
        if orders and spend > orders*campaign["plan"]["ad_cpa_minor"]:
            performance.append("next-plan-cpa-below-observed")
        max_cpa = campaign["scenarios"]["stress"]["max_target_cpa_minor"]
        if not orders or max_cpa is None or spend > orders*max_cpa:
            performance.append("observed-cpa-exceeds-next-stress-target")
    if demand_current and any(x["status"] in ("mixed", "corroborated-falling")
                              for x in demand["demand_signals"].values()):
        performance.append("adverse-or-conflicting-demand")

    latest_orders = complete[-1]["actual"]["placed_orders"] if complete else None
    # A proposed increase is bounded relative to the latest completed experiment,
    # not the largest or most profitable historical experiment.
    growth_exceeded = (plan_orders is not None and latest_orders is not None
                       and plan_orders*BPS > latest_orders*(BPS+policy.max_scale_growth_bps))
    if growth_exceeded:
        performance.append("proposed-growth-cap-exceeded")
    if risk:
        action, reasons = "suspend", risk
    elif (enough and failed >= policy.min_failed_experiments_to_discard
          and failed == len(complete) and net < 0 and not gaps
          and campaign is not None and campaign["status"] != "scenario-review-ready"):
        action, reasons = "discard", ["repeated-realized-losses", "next-plan-not-review-ready"]
    elif gaps:
        action, reasons = "hold", gaps
    elif performance:
        action, reasons = "optimize", performance
    elif plan_orders > latest_orders:
        action, reasons = "scale", ["observed-performance-and-next-plan-pass"]
    else:
        action, reasons = "hold", ["maintain-or-reduce-proposed-volume"]
    return {
        "version": VERSION, "currency": "COP", "product_ref": product, "as_of": data["as_of"],
        "policy_ref": data["policy_ref"], "policy": asdict(policy),
        "recommendation": action, "reasons": reasons, "risk_flags": risk,
        "evidence_gaps": gaps, "performance_flags": performance,
        "observed": {"completed_experiments": len(complete), "submitted_experiments": len(ordered),
                     "placed_orders": orders, "retained_orders": retained,
                     "failed_experiments": failed, "net_minor": net if complete else None,
                     "gross_realized_loss_minor": gross_loss if complete else None,
                     "margin": rational(Fraction(net, revenue) if revenue else None),
                     "retained_rate": rational(Fraction(retained, orders) if orders else None),
                     "cpa_minor": rational(Fraction(spend, orders) if orders else None),
                     "latest_experiment_orders": latest_orders},
        "next_plan": {"placed_orders": plan_orders, "direct_spend_minor": plan_spend,
                      "worst_case_loss_minor": plan_loss,
                      "assumption_ref": campaign["assumption_ref"] if campaign else None},
        "demand_status": required,
        "evidence_refs": {"operations": ops["evidence_ref"],
                          "learning_policy": history["policy_ref"] if history else None,
                          "baseline_sha256": [x["baseline_sha256"] for x in ordered],
                          "actual": [x["actual"]["evidence_ref"] for x in complete],
                          "demand_policy": demand["policy_ref"] if demand else None},
        "human_review_required": True, "evidence_authenticated": False,
        "spend_authorized": False, "execution_authorized": False, "woo_mutation": False,
    }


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
        result = classify(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object))
    except (ValueError, TypeError, RecursionError, OverflowError):
        p.exit(1, "Commercial action review blocked: review input contract privately.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
