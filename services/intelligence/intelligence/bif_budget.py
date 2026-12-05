"""BIF-13A: nonrevolving hypothetical budget in dedicated learning archives.

Use the existing ICO experiment ledger for atomic registration and settlement.
Nothing here grants real budget, cash, advertising or execution authority.
"""
from .bif_learning import _scope, freeze, reconcile
from .bif_reviews import _ref
from .bif_ledger import _run_id
from .bif_experiments import SimulationBudget
from .bif_market import _digest


def configure(ledger, *, expected_revision, actor_ref, policy_ref, budget):
    _scope(ledger)
    _ref(actor_ref)
    _ref(policy_ref)
    if type(budget) is not SimulationBudget:
        raise ValueError("Explicit hypothetical budget required")
    receipt = ledger.configure_budget(expected_revision, actor_ref=actor_ref,
        policy_ref=policy_ref, direct_spend_minor=budget.direct_spend_minor,
        loss_minor=budget.worst_loss_minor, evidence_required=False, sales_required=False)
    return dict(schema="bakata-bif-budget-configuration-v1", mode="synthetic",
                revision=receipt["revision"], event_sha256=receipt["sha256"],
                spend_authorized=False, execution_authorized=False)


def _budgeted(ledger):
    snapshot = _scope(ledger)
    if snapshot["budget"]["policy"] is None:
        raise ValueError("Configure hypothetical budget before registration")
    return snapshot


def reserve(ledger, reviews, funnel, run_id, candidate, assumptions=(), *, budget,
            expected_review_sha256, expected_revision, actor_ref, starts_on, ends_on):
    """Freeze a reviewed baseline and reserve budget in one ledger append.

    Existing replay_budget enforces both caps and blocks new registrations
    after a breach. No separate check-then-reserve write.
    """
    snapshot = _budgeted(ledger)
    if snapshot["revision"] != expected_revision:
        raise ValueError("Stale budget revision")
    return freeze(ledger, reviews, funnel, run_id, candidate, assumptions,
                  budget=budget, expected_review_sha256=expected_review_sha256,
                  expected_revision=expected_revision, actor_ref=actor_ref,
                  starts_on=starts_on, ends_on=ends_on)


def settle(ledger, experiment_ref, *, expected_revision, expected_baseline_sha256,
           actor_ref, outcome):
    _budgeted(ledger)
    # Deliberately do not reject overruns. Preserve the full simulated outcome
    # and let the existing ledger record breaches and freeze new reservations.
    return reconcile(ledger, experiment_ref, expected_revision=expected_revision,
                     expected_baseline_sha256=expected_baseline_sha256,
                     actor_ref=actor_ref, outcome=outcome)


def view(ledger, *, expected_head):
    _run_id(expected_head)
    snapshot = _scope(ledger)
    if snapshot["head_sha256"] != expected_head:
        raise ValueError("Budget snapshot changed")
    b = snapshot["budget"]
    policy = b["policy"]
    keys = ("reserved_spend_minor","reserved_loss_minor","consumed_spend_minor",
            "consumed_loss_minor","available_spend_minor","available_loss_minor",
            "spend_deficit_minor","loss_deficit_minor")
    totals = {k:b[k] for k in keys} if policy is not None else None
    registrations = {e["data"]["baseline"]["experiment_ref"]:
                     e["data"]["baseline"]["product_ref"] for e in snapshot["events"]
                     if e["kind"] == "registered"}
    products = {}
    for ident, reservation in b["reservations"].items():
        product = registrations[ident]
        group = products.setdefault(product, dict(reserved_spend_minor=0,
            reserved_loss_minor=0, consumed_spend_minor=0, consumed_loss_minor=0))
        if reservation["state"] == "reserved":
            for k in ("reserved_spend_minor","reserved_loss_minor"):
                group[k] += reservation[k]
        else:
            for k in ("consumed_spend_minor","consumed_loss_minor"):
                group[k] += reservation[k]
    result = dict(schema="bakata-bif-budget-review-v1", mode="synthetic",
                  currency="COP", as_of=snapshot["as_of"],
                  ledger_revision=snapshot["revision"], ledger_head_sha256=expected_head,
                  status=b["status"], hypothetical_policy=policy,
                  hypothetical_totals=totals, hypothetical_products=products,
                  hypothetical_reservations=b["reservations"], breaches=b.get("breaches",[]),
                  actual_cash_available_minor=None, real_spend_minor=None,
                  commercial_authorized=False, spend_authorized=False,
                  execution_authorized=False, woo_mutation=False)
    return dict(result, budget_digest=_digest(result))
