"""BIF-13B: hypothetical portfolio review; never reserves or executes."""
from dataclasses import dataclass, asdict, replace
from .bif_experiments import prepare, MAX_PROPOSALS, _amount
from .bif_budget import view
from .bif_learning import _product
from .bif_reviews import _candidate, _ref
from .bif_ledger import _run_id
from .bif_market import _digest
from .experiment_portfolio import Policy, report, candidate as evaluate
from .experiment_ledger import utc


@dataclass(frozen=True, slots=True)
class FixtureClassification:
    candidate_id: str
    preview_digest: str
    supplier_ref: str
    category_ref: str
    score_bps: int | None
    score_ref: str | None

    def __post_init__(self):
        _candidate(self.candidate_id)
        _run_id(self.preview_digest)
        _ref(self.supplier_ref)
        _ref(self.category_ref)
        if self.score_bps is None:
            if self.score_ref is not None:
                raise ValueError("Missing score must have no evidence reference")
        else:
            if type(self.score_bps) is not int or not 0 <= self.score_bps <= 10000:
                raise ValueError("Bounded hypothetical score required")
            _ref(self.score_ref)


def plan(funnel, run_id, learning, assumptions=(), classifications=(), *,
         budget, policy, policy_ref, max_product_spend_minor,
         max_product_loss_minor, expected_head, now):
    """Review a bounded batch against current hypothetical ledger balances.

    Supplier/category caps constrain this proposed batch, not historical
    exposure: historical supplier mappings are not verified. Product caps
    include reserved and consumed amounts across the existing archive.
    """
    if type(policy) is not Policy:
        raise ValueError("Explicit portfolio policy required")
    _ref(policy_ref)
    _amount(max_product_spend_minor)
    _amount(max_product_loss_minor)
    if (type(classifications) is not tuple or len(classifications)>MAX_PROPOSALS
            or any(type(x) is not FixtureClassification for x in classifications)):
        raise ValueError("Bounded fixture classifications required")
    before = view(learning, expected_head=expected_head)
    if before["hypothetical_policy"] is None:
        raise ValueError("Configured hypothetical budget required")
    if int(utc(learning.clock()).timestamp()) != now:
        raise ValueError("Portfolio clock must match trusted ledger clock")
    preview = prepare(funnel, run_id, assumptions, budget=budget, now=now)
    metadata = {c.candidate_id:c for c in classifications}
    if (len(metadata)!=len(classifications)
            or set(metadata)-{r["candidate_id"] for r in preview["rows"]}
            or any(c.preview_digest!=preview["preview_digest"] for c in classifications)):
        raise ValueError("Classifications do not match exact proposal")
    balances = before["hypothetical_totals"]
    effective = replace(policy,
        available_direct_spend_minor=min(policy.available_direct_spend_minor,
            balances["available_spend_minor"],budget.direct_spend_minor),
        available_loss_minor=min(policy.available_loss_minor,
            balances["available_loss_minor"],budget.worst_loss_minor))
    rows, eligible = {}, []
    for row in preview["rows"]:
        ident = row["candidate_id"]
        product = _product(ident)
        meta = metadata.get(ident)
        prior = before["hypothetical_products"].get(product,{})
        exposure_spend = prior.get("reserved_spend_minor",0)+prior.get("consumed_spend_minor",0)
        exposure_loss = prior.get("reserved_loss_minor",0)+prior.get("consumed_loss_minor",0)
        reasons = []
        if before["status"] != "budget-review-ready":
            reasons.append("budget-frozen")
        if meta is None:
            reasons.append("missing-fixture-classification")
        if row["campaign"] is None or row["draft"] is None:
            reasons.append("missing-campaign-or-draft")
        summary = dict(product_ref=product, candidate_id=ident,
                       hypothetical_prior_spend_minor=exposure_spend,
                       hypothetical_prior_loss_minor=exposure_loss,
                       hypothetical_score_bps=meta.score_bps if meta else None,
                       hypothetical_direct_spend_minor=None,
                       hypothetical_loss_minor=None, reasons=reasons,
                       status="blocked-by-inputs", commercial_authorized=False)
        rows[product] = summary
        if meta is None or row["campaign"] is None or row["draft"] is None:
            continue
        source = row["campaign"]
        item = dict(product_ref=product,supplier_ref=meta.supplier_ref,
                    category_ref=meta.category_ref,score_bps=meta.score_bps,
                    score_ref=meta.score_ref,campaign=dict(currency="COP",
                        assumption_ref=source["assumption_ref"],costs=source["costs"],
                        plan=source["plan"],scenarios={k:v["mix"] for k,v in source["scenarios"].items()}))
        checked = evaluate(item,effective)
        direct,loss = checked["direct_spend_minor"],checked["loss_minor"]
        summary.update(hypothetical_direct_spend_minor=direct,hypothetical_loss_minor=loss)
        if exposure_spend+direct>max_product_spend_minor:
            reasons.append("cumulative-product-spend-cap")
        if exposure_loss+loss>max_product_loss_minor:
            reasons.append("cumulative-product-loss-cap")
        reasons.extend(checked["reasons"])
        if not reasons:
            eligible.append(item)
    selection = report(dict(currency="COP",policy_ref=policy_ref,
                            policy=asdict(effective),candidates=eligible)) if eligible else None
    if selection is not None:
        for result in selection["candidates"]:
            row=rows[result["product_ref"]]
            row["status"]=result["status"]
            row["reasons"]=result["reasons"]
    after=view(learning,expected_head=expected_head)
    if after["budget_digest"]!=before["budget_digest"]:
        raise ValueError("Budget changed during portfolio review")
    payload=dict(schema="bakata-bif-portfolio-review-v1",mode="synthetic",
                 run_id=run_id,preview_digest=preview["preview_digest"],
                 budget_digest=before["budget_digest"],ledger_head_sha256=expected_head,
                 policy_ref=policy_ref,policy=asdict(effective),
                 classifications_digest=_digest([asdict(x) for x in sorted(classifications,key=lambda c:c.candidate_id)]),
                 max_product_spend_minor=max_product_spend_minor,
                 max_product_loss_minor=max_product_loss_minor,
                 concentration_scope="proposed-batch-only",
                 selected_for_fixture_review=selection["selected_product_refs"] if selection else [],
                 hypothetical_direct_spend_minor=selection["direct_spend_minor"] if selection else 0,
                 hypothetical_worst_loss_minor=selection["worst_case_loss_minor"] if selection else 0,
                 rows=[rows[key] for key in sorted(rows)],observed_score=None,
                 evidence_validated=False,reservation_created=False,
                 commercial_authorized=False,spend_authorized=False,
                 execution_authorized=False,woo_mutation=False)
    return dict(payload,portfolio_digest=_digest(payload))
