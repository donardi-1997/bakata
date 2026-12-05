"""BIF-12B: cross-check ICO learning and MKT reviewed cohorts in fixture scope.

No observed data authentication, attribution causality, BAA purchase inference,
or promotion to the live IC contract. Read-only projection of existing engines.
"""
import re
from fractions import Fraction

from .experiment_ledger import ExperimentLedger
from .experiment_learning import review, day, rational
from .marketing_reconciliation import report as reconcile_marketing
from .bif_market import _digest


def _ratio(n, d):
    return rational(Fraction(n, d)) if d else None


def project(ledger, metrics_batch, attribution, *, expected_head):
    if type(ledger) is not ExperimentLedger or not re.fullmatch(
            r"fixture-bif-reconciliation-[A-Za-z0-9_-]{1,64}", ledger.archive_ref):
        raise ValueError("Dedicated synthetic reconciliation archive required")
    if type(expected_head) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_head):
        raise ValueError("Explicit expected ledger head required")
    before = ledger.snapshot()
    if before["head_sha256"] != expected_head:
        raise ValueError("Reconciliation head changed")
    cohort = reconcile_marketing(ledger, metrics_batch, attribution)
    eid = cohort["experiment_ref"]
    registrations = [event["data"] for event in before["events"]
                     if event["kind"] in ("registered", "registered-linked")
                     and event["data"]["baseline"]["experiment_ref"] == eid]
    settlements = [event["data"] for event in before["events"]
                   if event["kind"] == "reconciled-sales"
                   and event["data"]["experiment_ref"] == eid]
    if len(registrations) != 1 or len(settlements) != 1:
        raise ValueError("Exact mature experiment settlement required")
    baseline, settled = registrations[0], settlements[0]
    if baseline["baseline_sha256"] != settled["baseline_sha256"]:
        raise ValueError("Mismatched baseline")
    entry, _ = review(dict(baseline=baseline["baseline"],
                           baseline_sha256=baseline["baseline_sha256"],
                           actual=settled["actual"]), day(before["as_of"]),
                      before["maturity_days"])
    totals = cohort["totals"]
    comparison = entry["comparison"]
    if (entry["status"] != "reconciled-for-review"
            or comparison["actual_net_minor"] != totals["contribution_minor"]
            or any(settled["actual"][k] != v for k,v in totals.items()
                   if k != "contribution_minor")):
        raise ValueError("Learning and marketing settlements disagree")
    after = ledger.snapshot()
    if (cohort["ledger_head_sha256"] != expected_head
            or before["head_sha256"] != after["head_sha256"]
            or before["as_of"] != after["as_of"]):
        raise ValueError("Reconciliation changed during read")
    paid = {k:sum(v["outcomes"][k] for v in cohort["paid_variants"])
            for k in ("placed_orders", "retained_orders", "failed_delivery_orders",
                      "returned_orders", "retained_revenue_minor")}
    spend = totals["ad_spend_minor"]
    view = dict(schema="bakata-bif-reconciliation-v1", mode="synthetic",
                currency="COP", as_of=before["as_of"], ledger_head_sha256=expected_head,
                ledger_revision=before["revision"],
                experiment_ref="fixture-bif-"+_digest([ledger.archive_ref,eid]),
                product_ref="fixture-bif-"+_digest([ledger.archive_ref,cohort["product_ref"]]),
                baseline_sha256=baseline["baseline_sha256"],
                sales_sha256=cohort["sales_sha256"],
                metrics_sha256=cohort["metrics_sha256"],
                manifest_sha256=cohort["manifest_sha256"],
                attribution_sha256=cohort["attribution_sha256"],
                status="fixture-reconciled-review", simulated_totals=totals,
                simulated_paid=paid,
                simulated_nonpaid={k:{name:v[name] for name in (
                    "placed_orders","retained_orders","failed_delivery_orders","returned_orders")}
                    for k,v in cohort["nonpaid"].items()},
                simulated_ratios=dict(
                    paid_placed_cpa_minor=_ratio(spend,paid["placed_orders"]),
                    paid_retained_cpa_minor=_ratio(spend,paid["retained_orders"]),
                    paid_retained_revenue_to_spend=_ratio(paid["retained_revenue_minor"],spend),
                    retained_rate=_ratio(totals["retained_orders"],totals["placed_orders"])),
                simulated_comparison={k.replace("actual_", "simulated_"):v
                                      for k,v in comparison.items()},
                observed_metrics=None, baa_purchase_verified=False,
                source_authenticated=False, causality_verified=False,
                score_updated=False, policy_updated=False, commercial_authorized=False,
                spend_authorized=False, execution_authorized=False,
                woo_mutation=False, ledger_mutation=False)
    return dict(view, reconciliation_digest=_digest(view))
