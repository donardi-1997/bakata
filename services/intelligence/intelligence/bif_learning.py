"""BIF-12A: prospective synthetic learning via the existing ICO ledger.

Never open a commercial archive or export fixture outcomes as observed sales.
"""
import re

from .bif_experiments import prepare, MAX_TEST_ORDERS
from .bif_ledger import _run_id
from .bif_market import _digest
from .bif_reviews import FixtureReviewLedger, _candidate, _ref
from .experiment_ledger import ExperimentLedger, utc
from .experiment_learning import report

PREFIX = "fixture-bif-"
MAX_EXPERIMENTS = 32


def _scope(ledger):
    if type(ledger) is not ExperimentLedger or not re.fullmatch(
            r"fixture-bif-learning-[A-Za-z0-9_-]{1,64}", ledger.archive_ref):
        raise ValueError("Dedicated fixture learning archive required")
    snapshot = ledger.snapshot()
    if len(snapshot["experiments"]) > MAX_EXPERIMENTS:
        raise ValueError("Fixture learning capacity exceeded")
    for event in snapshot["events"]:
        _ref(event["actor_ref"])
        data = event["data"]
        if event["kind"] == "budget-configured":
            _ref(data["policy_ref"])
            if (data.get("evidence_required") is not False
                    or data.get("sales_required") is not False):
                raise ValueError("Fixture budget policy only")
        elif event["kind"] == "registered":
            b = data["baseline"]
            for key in ("experiment_ref", "product_ref", "attribution_ref"):
                if not re.fullmatch(r"fixture-bif-[0-9a-f]{64}", b[key]):
                    raise ValueError("Non-BIF experiment identity")
            _ref(b["campaign"]["assumption_ref"])
            if b["campaign"]["plan"]["placed_orders"] > MAX_TEST_ORDERS:
                raise ValueError("Fixture order cap exceeded")
        elif event["kind"] == "reconciled":
            _ref(data["actual"]["evidence_ref"])
            if data["actual"]["placed_orders"] > MAX_TEST_ORDERS:
                raise ValueError("Fixture outcome cap exceeded")
        else:
            raise ValueError("Unexpected event in fixture learning archive")
    return snapshot


def _product(candidate):
    return PREFIX + _digest(_candidate(candidate))


def freeze(ledger, reviews, funnel, run_id, candidate, assumptions=(), *, budget,
           expected_review_sha256, expected_revision, actor_ref, starts_on, ends_on):
    """Register a prospective fixture baseline, once per review event.

    The review transaction fences concurrent revocation until registration
    completes. Independent databases are not a distributed transaction.
    """
    if type(reviews) is not FixtureReviewLedger:
        raise ValueError("Private fixture review ledger required")
    _ref(actor_ref)
    _run_id(expected_review_sha256)
    before = _scope(ledger)
    if len(before["experiments"]) >= MAX_EXPERIMENTS:
        raise ValueError("Fixture learning capacity reached")
    with reviews._transaction():
        now = int(utc(ledger.clock()).timestamp())
        state = reviews.status(funnel, run_id, candidate, assumptions, budget=budget, now=now)
        if (state["fixture_review_current"] is not True
                or state["latest"]["sha256"] != expected_review_sha256):
            raise ValueError("Current matching fixture review required")
        preview = prepare(funnel, run_id, assumptions, budget=budget, now=now)
        row, = [r for r in preview["rows"] if r["candidate_id"] == candidate]
        source = row["campaign"]
        campaign = dict(currency="COP", assumption_ref=source["assumption_ref"],
                        costs=source["costs"], plan=source["plan"],
                        scenarios={k:v["mix"] for k,v in source["scenarios"].items()})
        experiment = PREFIX + expected_review_sha256
        attribution = PREFIX + _digest([run_id, preview["preview_digest"], expected_review_sha256])
        receipt = ledger.register(expected_revision, actor_ref=actor_ref, experiment_ref=experiment,
                                  product_ref=_product(candidate), attribution_ref=attribution,
                                  starts_on=starts_on, ends_on=ends_on, campaign=campaign)
    return dict(schema="bakata-bif-learning-registration-v1", mode="synthetic",
                experiment_ref=experiment, review_sha256=expected_review_sha256,
                product_ref=_product(candidate), revision=receipt["revision"],
                event_sha256=receipt["sha256"], commercial_authorized=False,
                spend_authorized=False, execution_authorized=False, woo_mutation=False)


def reconcile(ledger, experiment_ref, *, expected_revision, expected_baseline_sha256,
              actor_ref, outcome):
    """Record synthetic terminal outcomes, not provider or WooCommerce data."""
    before = _scope(ledger)
    _ref(actor_ref)
    _run_id(expected_baseline_sha256)
    if (type(experiment_ref) is not str or experiment_ref not in before["experiments"]
            or type(outcome) is not dict):
        raise ValueError("Known fixture baseline and explicit outcomes required")
    _ref(outcome.get("evidence_ref"))
    n = outcome.get("placed_orders")
    if type(n) is not int or not 0 <= n <= MAX_TEST_ORDERS:
        raise ValueError("Bounded fixture outcomes required")
    # Existing ledger assigns recording date, enforces maturity, exclusive
    # terminal counts, immutable baseline, CAS and no duplicate evidence.
    receipt = ledger.reconcile(expected_revision, actor_ref=actor_ref,
                               experiment_ref=experiment_ref,
                               expected_baseline_sha256=expected_baseline_sha256,
                               actual=outcome)
    return dict(schema="bakata-bif-learning-settlement-v1", mode="synthetic",
                experiment_ref=experiment_ref, revision=receipt["revision"],
                event_sha256=receipt["sha256"], commercial_authorized=False,
                spend_authorized=False, execution_authorized=False, woo_mutation=False)


def learning(ledger, candidate, *, min_completed=2):
    before = _scope(ledger)
    product = _product(candidate)
    result = report(ledger.learning_input(product, policy_ref="fixture-bif-learning-v1",
                                         min_completed=min_completed))
    after = _scope(ledger)
    if (before["head_sha256"], before["as_of"]) != (after["head_sha256"], after["as_of"]):
        raise ValueError("Learning snapshot changed; retry read")
    # Avoid the observed IC report schema and the misleading 'actual' label.
    rows = []
    for original in result["experiments"]:
        row = dict(original)
        row["simulated_outcome"] = row.pop("actual")
        comparison = row.pop("comparison")
        if comparison is not None:
            comparison = {k.replace("actual_", "simulated_"):v
                          for k,v in comparison.items()}
        row["comparison"] = comparison
        rows.append(row)
    summary = result["summary"]
    if summary is not None:
        summary = {k.replace("actual_", "simulated_"):v for k,v in summary.items()}
    view = dict(schema="bakata-bif-learning-v1", mode="synthetic", currency="COP",
                product_ref=product, as_of=result["as_of"],
                maturity_days=result["maturity_days"], min_completed=min_completed,
                ledger_head_sha256=before["head_sha256"], ledger_revision=before["revision"],
                experiment_count=result["experiment_count"],
                simulated_completed_count=result["completed_count"],
                status=("fixture-descriptive-review" if summary is not None else "insufficient-evidence"),
                experiments=rows, simulated_summary=summary, observed_metrics=None,
                evidence_authenticated=False, forecast_validated=False,
                score_updated=False, policy_updated=False, commercial_authorized=False,
                spend_authorized=False, execution_authorized=False, woo_mutation=False)
    return dict(view, learning_digest=_digest(view))
