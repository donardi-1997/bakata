"""BIF-10A: inert, hypothetical experiment proposals; never an approval."""
from dataclasses import asdict, dataclass
import re

from .bif_ledger import FunnelLedger
from .bif_integration import MAX_AGE, _product_ref
from .bif_economics import COST_FIELDS
from .bif_market import _digest
from .campaign_economics import (CampaignCosts, CampaignPlan, OutcomeMix,
                                 MAX_MINOR, report as campaign_report)
from .research_receipts import timestamp

MAX_PROPOSALS = 5
MAX_TEST_ORDERS = 30


def _amount(value):
    if type(value) is not int or not 0 <= value <= MAX_MINOR:
        raise ValueError("Explicit bounded hypothetical amount required")


@dataclass(frozen=True, slots=True)
class ExperimentAssumption:
    candidate_id: str
    evidence_ref: str
    report_digest: str
    failed_delivery_loss_minor: int
    return_loss_minor: int
    plan: CampaignPlan
    base: OutcomeMix
    stress: OutcomeMix

    def __post_init__(self):
        if type(self.candidate_id) is not str or not re.fullmatch(
                r"synthetic:dropify:7:[1-9][0-9]{0,29}", self.candidate_id):
            raise ValueError("Synthetic candidate identity required")
        if type(self.evidence_ref) is not str or not re.fullmatch(
                r"fixture-[A-Za-z0-9_-]{1,96}", self.evidence_ref):
            raise ValueError("Fixture assumptions required")
        if type(self.report_digest) is not str or not re.fullmatch(
                r"[0-9a-f]{64}", self.report_digest):
            raise ValueError("Funnel report digest required")
        _amount(self.failed_delivery_loss_minor)
        _amount(self.return_loss_minor)
        if (type(self.plan) is not CampaignPlan or type(self.base) is not OutcomeMix
                or type(self.stress) is not OutcomeMix
                or self.plan.placed_orders > MAX_TEST_ORDERS):
            raise ValueError("Bounded explicit campaign assumptions required")


@dataclass(frozen=True, slots=True)
class SimulationBudget:
    direct_spend_minor: int
    worst_loss_minor: int

    def __post_init__(self):
        _amount(self.direct_spend_minor)
        _amount(self.worst_loss_minor)


def prepare(ledger, run_id, assumptions=(), *, budget, now):
    """Produce a read-only proposal from an exact completed fixture run.

    Campaign outcome costs are explicit assumptions; no real demand or spend
    is inferred. Budget is a hypothetical cap, not available cash.
    """
    timestamp(now)
    if type(ledger) is not FunnelLedger or type(budget) is not SimulationBudget:
        raise ValueError("Private ledger and explicit simulation budget required")
    stored = ledger._completed_inputs(run_id)
    if stored is None:
        raise ValueError("Completed run required")
    frozen, costs, report = stored
    if (not frozen.as_of <= now <= frozen.as_of + MAX_AGE
            or report["mode"] != "synthetic" or report["commercial_authorized"] is not False
            or report["coverage_verified"] is not False or report["provider_queries"] != 0):
        raise ValueError("Fresh synthetic snapshot required")
    if (type(assumptions) is not tuple or len(assumptions) > MAX_PROPOSALS
            or any(type(a) is not ExperimentAssumption for a in assumptions)):
        raise ValueError("Bounded experiment assumptions required")
    by_id = {a.candidate_id: a for a in assumptions}
    if len(by_id) != len(assumptions) or set(by_id) - set(frozen.shortlist):
        raise ValueError("Duplicate or out-of-scope experiment")
    if any(a.report_digest != report["report_digest"] for a in assumptions):
        raise ValueError("Assumptions belong to another report")
    cost_by_id = {c.candidate_id: c for c in costs}
    rows = []
    spend = loss = 0
    for row in report["results"]:
        ident = row["candidate_id"]
        assumption = by_id.get(ident)
        cost = cost_by_id.get(ident)
        scenario = row["scenarios"]["median"] if row["scenarios"] else None
        reasons = ["synthetic-only", "no-confirmed-equivalence", "human-approval-required"]
        simulation = None
        if assumption is None:
            reasons.append("missing-campaign-assumptions")
        if cost is None or any(getattr(cost, k) is None for k in COST_FIELDS):
            reasons.append("missing-unit-costs")
        if scenario is None:
            reasons.append("missing-market-price-scenario")
        elif scenario["contribution_minor"] <= 0:
            reasons.append("nonpositive-unit-contribution")
        if (assumption is not None and cost is not None and scenario is not None
                and not row["missing_costs"] and scenario["contribution_minor"] > 0):
            # BIF contribution includes a return reserve. Remove it from the
            # retained outcome and model return loss explicitly in IC-01.
            retained = (scenario["price_minor"] - scenario["contribution_minor"]
                        - cost.return_reserve_minor)
            if not 0 <= retained <= MAX_MINOR:
                reasons.append("retained-cost-outside-contract")
            else:
                campaign_cost = CampaignCosts(scenario["price_minor"], retained,
                                              assumption.failed_delivery_loss_minor,
                                              assumption.return_loss_minor)
                simulation = campaign_report(dict(currency="COP",
                    assumption_ref=assumption.evidence_ref, costs=asdict(campaign_cost),
                    plan=asdict(assumption.plan), scenarios={
                        "base": asdict(assumption.base), "stress": asdict(assumption.stress)}))
                spend += (simulation["scenarios"]["base"]["planned_ad_spend_minor"]
                          + assumption.plan.fixed_test_cost_minor)
                loss += max(s["worst_case_test_loss_minor"] for s in simulation["scenarios"].values())
                if simulation["status"] != "scenario-review-ready":
                    reasons.append("campaign-scenario-blocked")
        draft = None
        if scenario is not None and scenario["contribution_minor"] > 0:
            # Distinct schema; deliberately not accepted by ApprovedDraftSandbox.
            draft = dict(schema="bakata-bif-inert-draft-v1", status="draft",
                         visibility="hidden", sellable_stock=0, active_price_minor=None,
                         proposed_price_minor=scenario["price_minor"],
                         publication_authorized=False, woo_mutation=False)
        rows.append(dict(product_ref=_product_ref(ident), candidate_id=ident,
                         draft=draft, campaign=simulation,
                         assumptions_digest=_digest(asdict(assumption)) if assumption else None,
                         reasons=reasons, approved=False, eligible_for_test=False))
    within = spend <= budget.direct_spend_minor and loss <= budget.worst_loss_minor
    result = dict(schema="bakata-bif-experiment-preview-v1", mode="synthetic",
                  run_id=run_id, report_digest=report["report_digest"],
                  as_of=frozen.as_of, hypothetical_budget=asdict(budget),
                  hypothetical_direct_spend_minor=spend,
                  hypothetical_worst_loss_minor=loss,
                  hypothetical_budget_respected=within,
                  rows=rows, commercial_authorized=False, spend_authorized=False,
                  execution_authorized=False, woo_mutation=False, provider_queries=0)
    return dict(result, preview_digest=_digest(result))
