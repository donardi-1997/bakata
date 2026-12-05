"""BIF-08A: read-only handoffs from a verified synthetic terminal run.

Never send fixture evidence to observed commerce, marketing or analytics stores.
The optional BBA adapter is a read-only consumer with a fail-closed screening gate.
"""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib

from .bif_ledger import FunnelLedger
from .bif_market import _digest
from .bif_screening import build_screening
from .commercial_action import Policy, classify
from .research_receipts import timestamp

MAX_AGE = 86400
# Deliberately conservative fixture policy, not a commercial recommendation.
REVIEW_POLICY = Policy(
    min_completed=2, min_placed_orders=1, min_retained_bps=1,
    min_realized_margin_bps=1, max_history_age_days=1, max_plan_age_days=0,
    max_demand_lag_weeks=0, max_gross_realized_loss_minor=0,
    available_direct_spend_minor=0, available_loss_minor=0,
    min_failed_experiments_to_discard=2, max_scale_growth_bps=1,
    required_demand_metric="placed-order-rate")


def _completed(ledger, run_id, now):
    if type(ledger) is not FunnelLedger:
        raise ValueError("Private funnel ledger required")
    timestamp(now)
    result = ledger.completed_plan(run_id)
    if result is None:
        raise ValueError("Completed funnel run required")
    frozen, report = result
    if now < frozen.as_of:
        raise ValueError("Future funnel snapshot")
    if (report["mode"] != "synthetic" or report["commercial_authorized"] is not False
            or report["coverage_verified"] is not False or report["provider_queries"] != 0):
        raise ValueError("Synthetic read-only run required")
    return frozen, report, now - frozen.as_of > MAX_AGE


def _product_ref(ident):
    return "bif-" + hashlib.sha256(ident.encode()).hexdigest()[:32]


def _commercial(row, date, source):
    # Unknown operations, no fabricated history, demand or campaign inputs.
    result = classify(dict(currency="COP", product_ref=_product_ref(row["candidate_id"]),
                           as_of=date, policy_ref="bif-fixture-hold-v1",
                           policy=asdict(REVIEW_POLICY),
                           operations=dict(evidence_ref="fixture-" + source,
                                           reviewed_on=date, status="unknown"),
                           learning=None, demand=None, next_plan=None))
    if (result["recommendation"] != "hold" or result["spend_authorized"]
            or result["execution_authorized"] or result["woo_mutation"]):
        raise ValueError("Unexpected commercial engine result")
    # Do not project the legacy engine's zero counters as observed activity.
    return dict(product_ref=result["product_ref"], action=result["recommendation"],
                reasons=result["evidence_gaps"], observed_metrics=None,
                next_plan=None, spend_authorized=False)


def review_bundle(ledger, run_id, *, now):
    """A distinct fixture review contract, never the IC/ICO/MKT/BAA live schema."""
    frozen, report, stale = _completed(ledger, run_id, now)
    date = datetime.fromtimestamp(frozen.as_of, timezone.utc).date().isoformat()
    screening_by_id = {
        row["candidate_id"]: build_screening(row) for row in report["results"]
    }
    rows = []
    for row in report["results"]:
        ic = _commercial(row, date, report["report_digest"])
        rows.append(dict(product_ref=ic["product_ref"], candidate_id=row["candidate_id"],
                          market_status=row["market_status"], score=None,
                          blockers=row["blockers"], missing_costs=row["missing_costs"],
                          screening=screening_by_id[row["candidate_id"]],
                          commercial=ic,
                         operational=dict(status="blocked", reason="no-approved-experiment"),
                         marketing=dict(status="blocked", reason="no-approved-campaign"),
                         analytics=dict(status="blocked", reason="no-observed-outcomes"),
                         commercial_authorized=False))
    payload = dict(schema="bakata-bif-integration-v2", mode="synthetic",
                   run_id=run_id, as_of=frozen.as_of,
                   report_digest=report["report_digest"], stale=stale,
                   scanned=report["scanned"], shortlist_count=len(rows),
                   truncated=report["truncated"], coverage_verified=False,
                   rows=rows, routes=dict(
                       bba="blocked-stale" if stale else "fixture-input-only",
                       ic="fixture-hold-review",
                       ico="blocked-no-approved-experiment",
                       mkt="blocked-no-approved-campaign",
                       baa="blocked-no-observed-outcomes"),
                   commercial_authorized=False, spend_authorized=False,
                   execution_authorized=False, provider_queries=0)
    return dict(payload, bundle_digest=_digest(payload))


def agent_pages(ledger, run_id, *, now):
    """Exact frozen page/FilterResult pairs for the existing BBA adapter.

    Global shortlist has already been allocated. Empty pages never dispatch.
    Historical snapshots can be reviewed but cannot be routed to agents.
    """
    frozen, report, stale = _completed(ledger, run_id, now)
    if stale:
        raise ValueError("Stale snapshot cannot route to BBA")
    return tuple(("bif-" + run_id + "-p" + str(index), result, page)
                 for index, (result, page) in enumerate(zip(frozen.filters, frozen.pages))
                 if result.shortlist)


def build_agent_inputs(ledger, run_id, *, now):
    """Call the existing BBA adapter if installed; no Bedrock invocation.

    Import is deferred so BIF remains
    deployable and testable independently, and missing integration fails closed.
    """
    pages = agent_pages(ledger, run_id, now=now)
    if not pages:
        return ()
    completed = ledger.completed_plan(run_id)
    if completed is None:
        raise ValueError("Completed funnel run required")
    _, report = completed
    economics_by_id = {row["candidate_id"]: row for row in report["results"]}
    shortlist = {ident for _, result, _ in pages for ident in result.shortlist}
    if len(economics_by_id) != len(report["results"]) or set(economics_by_id) != shortlist:
        raise ValueError("BIF economics do not exactly cover the frozen shortlist")
    try:
        from bba_runtime.bif_adapter import build_run_input
    except ModuleNotFoundError as exc:
        raise ValueError("BBA adapter not installed") from exc
    outputs = []
    for page_id, result, page in pages:
        screening_by_id = {
            ident: build_screening(economics_by_id[ident])
            for ident in result.shortlist
        }
        output = build_run_input(
            result, page, run_id=page_id, screening_by_id=screening_by_id)
        _verify_agent_input(output, page_id, result, page, screening_by_id)
        outputs.append(output)
    return tuple(outputs)


def _verify_agent_input(output, page_id, result, page, screening_by_id):
    """Verify BBA's output against the exact immutable BIF handoff.

    This is a contract consistency check, not authentication of the adapter
    executable. The installed BBA package is trusted code.
    """
    expected_policy = dict(available_direct_spend_minor=0, available_loss_minor=0,
                           max_supplier_loss_minor=1, max_products=1,
                           max_per_supplier=1, max_per_category=1, min_score_bps=1)
    if (type(output) is not dict or set(output) != {
             "schema","run_id","bif_filter","candidates","policy_ref","portfolio_policy"}
            or output["schema"] != "bakata-bba-run-v2"
            or output["run_id"] != page_id
            or _digest(output["bif_filter"]) != _digest(result.summary())
            or output["policy_ref"] != "bif-"+result.policy_digest[:32]
            or _digest(output["portfolio_policy"]) != _digest(expected_policy)):
        raise ValueError("Unexpected BBA fixture envelope")
    rows = output["candidates"]
    if type(rows) is not list or len(rows) != len(result.shortlist):
        raise ValueError("Unexpected BBA shortlist")
    by_id = {c.candidate_id:c for c in page}
    for ident, actual in zip(result.shortlist, rows):
        c = by_id[ident]
        category = ("category-"+hashlib.sha256("\\n".join(sorted(c.categories)).encode("utf-8")).hexdigest()[:32]
                    if c.categories else "unknown-category")
        expected = dict(candidate_id=ident,portfolio_ref=_product_ref(ident),title=c.title[:200],
                        source_digest=c.source_digest,page_sha256=c.page_sha256,
                        quality_flags=list(c.quality_flags),stock_reported=c.stock_reported,
                        score_bps=None,score_ref=None,screening=screening_by_id[ident],
                        supplier_ref="unknown-supplier",
                        category_ref=category,campaign=None,
                        evidence_domains={name:dict(status="missing",refs=[],facts={})
                                          for name in ("market","supplier","fulfillment","customer_policy")})
        if type(actual) is not dict or _digest(actual) != _digest(expected):
            raise ValueError("Unexpected BBA candidate evidence")
