"""Conservative commercial review classification of an exact fixture candidate.

Recompute market and economic decisions from source inputs. Never consume a
precomputed score, caller-provided readiness flag or published commercial
authorization. Held catalogue observations stay in the existing upstream
WordPress retention gate: they cannot have an eligible research snapshot.
"""
import json

from .observed_market import validate, digest
from .observed_market_return import BINDING
from .observed_market_escalation import assess_fixture
from .observed_economics import prepare
from .observed_campaign import prepare_campaign
from .research_receipts import timestamp

POLICY = "observed-commercial-review-fixture-v1"
MARKET_GAPS = ("price-information-incomplete","availability-information-incomplete",
               "wide-reported-price-spread","same-url-discrepancy")


def _hash(value):
    return digest(json.dumps(value,sort_keys=True,separators=(",",":"),
                             ensure_ascii=False,allow_nan=False))


def classify_fixture(snapshot, *, now, journal=None, batch_id=None, quota=None,
                     attempt_state=None, review=None, assumptions=None):
    """Return an explanatory advisory category, never eligibility or a score.

    Missing evidence is explicit. Invalid, held, mismatched or expired inputs
    are refused instead of being treated as zero or ignored. All supplied
    inputs are checked even when another gate would already block the result.
    """
    timestamp(now)
    validate(snapshot,now)
    if (journal is None) != (batch_id is None):
        raise ValueError("exact journal and batch required")
    if journal is None and (quota is not None or attempt_state is not None):
        raise ValueError("quota without market assessment")
    if assumptions is not None and review is None:
        raise ValueError("campaign without cost review")

    market=None if journal is None else assess_fixture(
        journal,batch_id,snapshot,now=now,quota=quota,attempt_state=attempt_state)
    unit=None if review is None else prepare(snapshot,review,now=now)
    campaign=None if assumptions is None else prepare_campaign(
        snapshot,review,assumptions,now=now)

    reasons=[]
    market_ready=(market is not None
                  and market["decision"]=="review-existing-references"
                  and not any(reason in MARKET_GAPS for reason in market["reasons"]))
    if market is None:
        reasons.append("market-not-assessed")
    elif not market_ready:
        reasons.append("market-review-incomplete")
    if unit is None:
        reasons.append("cost-review-missing")
    elif unit["status"]=="incomplete":
        reasons.append("cost-inputs-incomplete")
    elif unit["status"]=="nonpositive-contribution":
        reasons.append("nonpositive-unit-contribution")
    if campaign is None:
        reasons.append("cod-scenarios-missing")
    elif campaign["status"]=="blocked-by-assumptions":
        reasons.append("cod-scenario-blocked")

    # An adverse declared scenario is not a verdict on the product itself.
    # No positive classification can override missing evidence or risk limits.
    if ((unit is not None and unit["status"]=="nonpositive-contribution")
            or (campaign is not None and campaign["status"]=="blocked-by-assumptions")):
        category="scenario-blocked"
    elif not market_ready:
        category="requires-research"
    elif unit is None or unit["status"]!="scenario-prepared" or campaign is None:
        category="requires-economic-review"
    else:
        category="priority-for-human-review"

    # These independent gates remain even when all fixture inputs look favorable.
    reasons.extend(("fixture-evidence-only","market-equivalence-unverified",
                    "demand-unverified","cost-evidence-unverified",
                    "operational-admission-required"))
    market_summary=None if market is None else {
        "batch_id":market["batch_id"],"assessment_sha256":_hash(market),
        "decision":market["decision"],"reasons":market["reasons"],
        "counts":market["counts"],"pilot":market["pilot"]}
    economics=None if unit is None else {
        "review_sha256":unit["review_sha256"],"valid_until":unit["valid_until"],
        "status":unit["status"],"missing_inputs":unit["missing_inputs"],
        "contribution_minor":unit["contribution_minor"],
        "unit_break_even_ad_cost_minor":unit["unit_break_even_ad_cost_minor"]}
    cod=None if campaign is None else {
        "assumption_sha256":campaign["assumption_sha256"],
        "valid_until":campaign["valid_until"],"status":campaign["status"],
        "scenarios":{name:{k:result[k] for k in (
            "status","reasons","expected_net_test_floor_minor",
            "worst_case_test_loss_minor","loss_cap_respected_in_model")}
            for name,result in campaign["campaign"]["scenarios"].items()}}
    return {"schema":"bakata-fixture-commercial-classification-v1","policy":POLICY,
            "binding":{k:snapshot[k] for k in BINDING},"checked_at":now,
            "category":category,"reasons":reasons,"market":market_summary,
            "economics":economics,"cod":cod,"currency":"COP","unit":"minor-100-per-peso",
            "fixture_only":True,"score":None,"ranking":None,"eligible_for_test":False,
            "latest_observation_verified":False,"variant_verified":False,
            "equivalence_verified":False,"demand_verified":False,"forecast_validated":False,
            "provider_called":False,"model_called":False,"persistence_authorized":False,
            "commercial_authorized":False,"dispatch_authorized":False,"spend_authorized":False}
