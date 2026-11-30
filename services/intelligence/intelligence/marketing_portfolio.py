"""Offline portfolio view from accepted marketing reviews on one ICO ledger."""
from contextlib import ExitStack
from fractions import Fraction

from .experiment_ledger import ExperimentLedger, canonical, digest
from .marketing_center import AUTHORITY, export
from .marketing_review_store import ReviewStore

MAX_EXPERIMENTS = 10
MAX_BYTES = 262144


def _identity(snapshot):
    return (snapshot["archive_ref"], snapshot["revision"], snapshot["head_sha256"],
            snapshot["as_of"])


def _ratio(n, d):
    if not d:
        return None
    ratio = Fraction(n, d)
    return dict(numerator=ratio.numerator, denominator=ratio.denominator)


def report(ledger, stores):
    """Selected, reviewed experiments only; no sum across ad sources.

    Use trusted local store handles, never request-provided paths. Fail the
    entire projection if any selected review is missing, invalid or stale.
    """
    if not isinstance(ledger, ExperimentLedger):
        raise ValueError("Verified ledger required")
    if type(stores) not in (list, tuple) or not 1 <= len(stores) <= MAX_EXPERIMENTS:
        raise ValueError("Invalid portfolio selection size")
    if any(not isinstance(s, ReviewStore) or s.scope[0] != ledger.archive_ref
           for s in stores):
        raise ValueError("Review store scope mismatch")
    if len({s.scope for s in stores}) != len(stores):
        raise ValueError("Duplicate experiment selection")
    selected = sorted(stores, key=lambda s: s.scope[1])
    before = ledger.snapshot()
    identity = _identity(before)
    rows = []
    with ExitStack() as stack:
        # Hold all review read transactions until the final ledger check.
        for store in selected:
            stack.enter_context(store.transaction())
            record, head = store._read()
            if record is None:
                raise ValueError("Selected experiment lacks accepted review")
            view = export(ledger, **record["config"])
            if ((view["archive_ref"], view["experiment_ref"]) != store.scope
                    or (view["archive_ref"], view["ledger_revision"],
                        view["ledger_head_sha256"], view["as_of"]) != identity
                    or any(view[k] is not False for k in AUTHORITY)):
                raise ValueError("Inconsistent portfolio evidence")
            totals = view["totals"]
            paid_placed = sum(v["placed_orders"] for v in view["variants"])
            paid_retained = sum(v["retained_orders"] for v in view["variants"])
            paid_revenue = sum(v["retained_revenue_minor"] for v in view["variants"])
            spend = totals["ad_spend_minor"]
            rows.append({
                **{k:view[k] for k in ("experiment_ref","product_ref","platform",
                     "start_utc","end_utc","mature_on","recommendation","reasons",
                     "manifest_sha256","metrics_sha256","sales_sha256",
                     "attribution_sha256","baseline_sha256","policy_sha256","evaluation_sha256")},
                "review_revision":record["revision"], "review_head_sha256":head,
                "config_sha256":record["config_sha256"],
                "campaign_count":len({v["campaign_ref"] for v in view["variants"]}),
                "variant_count":len(view["variants"]),
                "totals":totals,
                "paid_attributed":dict(placed_orders=paid_placed, retained_orders=paid_retained,
                    retained_revenue_minor=paid_revenue,
                    cpa_placed_minor=_ratio(spend,paid_placed),
                    cpa_retained_minor=_ratio(spend,paid_retained),
                    roas_retained=_ratio(paid_revenue,spend)),
            })
        if _identity(ledger.snapshot()) != identity:
            raise ValueError("Ledger changed during portfolio evaluation")
        result = dict(schema="bakata-marketing-portfolio-v1",mode="offline-review",
            currency="COP",archive_ref=identity[0],ledger_revision=identity[1],
            ledger_head_sha256=identity[2],as_of=identity[3],
            coverage="selected-reviewed-experiments-only",experiment_count=len(rows),
            ledger_experiment_count=len(before["experiments"]),experiments=rows,
            portfolio_totals=None,aggregation_blocked_reason="cross-experiment-cost-coverage-unverified",
            comparative_winner_declared=False,**{k:False for k in AUTHORITY})
        result["portfolio_sha256"] = digest(canonical(result))
        if len(canonical(result).encode("ascii")) > MAX_BYTES:
            raise ValueError("Portfolio projection too large")
        return result
