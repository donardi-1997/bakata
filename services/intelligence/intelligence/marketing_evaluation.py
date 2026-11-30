"""Read-only descriptive campaign evaluation over verified ICO settlement evidence."""
from fractions import Fraction

from .campaign_economics import BPS, MAX_MINOR, report as campaign_report
from .experiment_learning import day, integer, rational, review
from .experiment_sales import digest
from .marketing_attribution import _record
from .marketing_reconciliation import OUTCOME_FIELDS, report as reconcile
from .references import ref

VERSION = "marketing-evaluation-v1"
POLICY_FIELDS = {"policy_ref","min_paid_orders","min_retained_bps","min_margin_bps",
                 "max_uncertain_bps","max_group_loss_minor"}
COSTS = ("retained_cost_minor","failed_delivery_loss_minor","return_loss_minor")


def _validate_policy(policy):
    _record(policy, POLICY_FIELDS)
    ref(policy["policy_ref"])
    integer(policy["min_paid_orders"],1,40)
    integer(policy["min_retained_bps"],1,BPS)
    integer(policy["min_margin_bps"],1,BPS)
    integer(policy["max_uncertain_bps"],0,BPS)
    integer(policy["max_group_loss_minor"],0,MAX_MINOR)


def _ratio(n,d):
    return rational(Fraction(n,d)) if d else None


def _metrics(outcomes, spend):
    placed, retained = outcomes["placed_orders"], outcomes["retained_orders"]
    revenue = outcomes["retained_revenue_minor"]
    net = revenue - sum(outcomes[k] for k in COSTS) - spend
    return {**outcomes, "ad_spend_minor":spend,
            "cpa_placed_minor":_ratio(spend,placed),
            "cpa_retained_minor":_ratio(spend,retained),
            "retained_rate":_ratio(retained,placed),
            "failed_delivery_or_cancelled_rate":_ratio(outcomes["failed_delivery_orders"],placed),
            "return_rate":_ratio(outcomes["returned_orders"],placed),
            "roas_retained":_ratio(revenue,spend),
            "roas_gross":None, "delivery_rate":None,
            "contribution_before_fixed_minor":net,
            "margin_before_fixed":_ratio(net,revenue)}


def _combine(groups):
    return _metrics({k:sum(x["outcomes"][k] for x in groups) for k in OUTCOME_FIELDS},
                    sum(x["ad_spend_minor"] for x in groups))


def _group_review(metrics, policy, uncertain, max_cpa):
    if -metrics["contribution_before_fixed_minor"] > policy["max_group_loss_minor"]:
        return "suspend-review", ["group-observed-loss-cap-exceeded"]
    reasons = []
    n, r = metrics["placed_orders"], metrics["retained_orders"]
    revenue, spend = metrics["retained_revenue_minor"], metrics["ad_spend_minor"]
    net = metrics["contribution_before_fixed_minor"]
    if n < policy["min_paid_orders"]:
        reasons.append("insufficient-paid-orders")
    if uncertain:
        reasons.append("uncertain-attribution")
    if spend == 0:
        reasons.append("no-observed-ad-spend")
    if reasons:
        return "hold-review", reasons
    if net <= 0:
        reasons.append("nonpositive-contribution-before-fixed")
    if r*BPS < n*policy["min_retained_bps"]:
        reasons.append("below-retained-rate")
    if not revenue or net*BPS < revenue*policy["min_margin_bps"]:
        reasons.append("below-margin-before-fixed")
    if max_cpa is None or spend > n*max_cpa:
        reasons.append("above-frozen-stress-target-cpa")
    return ("optimize-review", reasons) if reasons else (
        "candidate-review", ["descriptive-thresholds-met-before-fixed"])


def report(ledger, metrics_batch, attribution, policy):
    """Recompute MKT-03 and IC-05 from the same ledger revision.

    Reviews are descriptive, not comparative causal tests or spending approvals.
    """
    _validate_policy(policy)
    r = reconcile(ledger,metrics_batch,attribution)
    s = ledger.snapshot()
    if (s["archive_ref"],s["revision"],s["head_sha256"]) != (
            r["archive_ref"],r["ledger_revision"],r["ledger_head_sha256"]):
        raise ValueError("Ledger changed during evaluation")
    eid = r["experiment_ref"]
    reg = next(e["data"] for e in s["events"] if e["kind"] in (
        "registered","registered-linked") and e["data"]["baseline"]["experiment_ref"] == eid)
    settled = next(e["data"] for e in s["events"] if e["kind"] == "reconciled-sales"
                   and e["data"]["experiment_ref"] == eid)
    historical, _ = review({"baseline":reg["baseline"],"baseline_sha256":reg["baseline_sha256"],
                            "actual":settled["actual"]},day(s["as_of"]),s["maturity_days"])
    compare = historical["comparison"]
    if compare["actual_net_minor"] != r["totals"]["contribution_minor"]:
        raise ValueError("IC-05 and marketing totals disagree")
    frozen = campaign_report(reg["baseline"]["campaign"])
    max_cpa = frozen["scenarios"]["stress"]["max_target_cpa_minor"]
    t = r["totals"]
    uncertain_orders = sum(r["nonpaid"][k]["placed_orders"] for k in ("ambiguous","unattributed"))
    uncertain = uncertain_orders*BPS > t["placed_orders"]*policy["max_uncertain_bps"]
    variants, campaigns, by_campaign = [], [], {}
    for v in r["paid_variants"]:
        by_campaign.setdefault(v["campaign_ref"],[]).append(v)
        metrics = _combine([v])
        action, reasons = _group_review(metrics,policy,uncertain,max_cpa)
        variants.append(dict(campaign_ref=v["campaign_ref"],variant_ref=v["variant_ref"],
                             metrics=metrics,recommendation=action,reasons=reasons))
    for campaign, group in sorted(by_campaign.items()):
        metrics = _combine(group)
        action,reasons = _group_review(metrics,policy,uncertain,max_cpa)
        campaigns.append(dict(campaign_ref=campaign,metrics=metrics,recommendation=action,reasons=reasons))
    risk, performance, gaps = [], [], []
    if compare["realized_loss_cap_exceeded"]:
        risk.append("frozen-experiment-loss-cap-exceeded")
    if -t["contribution_minor"] > policy["max_group_loss_minor"]:
        risk.append("experiment-observed-loss-cap-exceeded")
    if any(v["recommendation"] == "suspend-review" for v in variants+campaigns):
        risk.append("campaign-or-variant-loss-cap-exceeded")
    if t["contribution_minor"] <= 0:
        performance.append("nonpositive-experiment-contribution")
    if compare["below_planned_stress"]:
        performance.append("below-frozen-stress")
    if not t["retained_revenue_minor"] or t["contribution_minor"]*BPS < t["retained_revenue_minor"]*policy["min_margin_bps"]:
        performance.append("below-experiment-margin")
    if not t["placed_orders"] or t["retained_orders"]*BPS < t["placed_orders"]*policy["min_retained_bps"]:
        performance.append("below-experiment-retained-rate")
    paid = _combine(r["paid_variants"])
    if paid["placed_orders"] < policy["min_paid_orders"]:
        gaps.append("insufficient-paid-orders")
    if uncertain:
        gaps.append("uncertain-attribution")
    if not paid["ad_spend_minor"]:
        gaps.append("no-observed-ad-spend")
    if risk:
        action,reasons = "suspend-review",risk
    elif performance:
        action,reasons = "optimize-review",performance
    else:
        action,reasons = "hold-review",gaps or ["product-decision-requires-IC-06-ICO-06"]
    return dict(version=VERSION, archive_ref=r["archive_ref"],ledger_revision=r["ledger_revision"],
                ledger_head_sha256=r["ledger_head_sha256"],as_of=s["as_of"],
                product_ref=r["product_ref"],experiment_ref=eid,platform=r["platform"],currency="COP",
                start_utc=r["start_utc"],end_utc=r["end_utc"],
                manifest_sha256=r["manifest_sha256"],metrics_sha256=r["metrics_sha256"],
                sales_sha256=r["sales_sha256"],attribution_sha256=r["attribution_sha256"],
                baseline_sha256=reg["baseline_sha256"],policy=dict(policy),policy_sha256=digest(policy),
                frozen_stress_target_cpa_minor=max_cpa, variants=variants,campaigns=campaigns,
                nonpaid=r["nonpaid"],uncertain_orders=uncertain_orders,
                uncertain_rate=_ratio(uncertain_orders,t["placed_orders"]),
                experiment={**t,"paid_attributed":paid,"recommendation":action,"reasons":reasons,
                            "risk_flags":risk,"performance_flags":performance,"evidence_gaps":gaps,
                            "below_planned_stress":compare["below_planned_stress"],
                            "realized_loss_cap_exceeded":compare["realized_loss_cap_exceeded"],
                            "mature_on":historical["mature_on"]},
                unallocated_fixed_test_cost_minor=r["unallocated_fixed_test_cost_minor"],
                winner_declared=False,causality_verified=False,source_authenticated=False,
                human_review_required=True,spend_authorized=False,execution_authorized=False,
                woo_mutation=False,ledger_mutation=False)
