"""Observation-bound offline COD scenarios; no campaign activation.

Use the existing reviewed unit preparation and campaign economics engine.
Evidence references are attestations, not authentication. The caller must
obtain the authoritative latest snapshot before any future publication.
"""
import json

from .observed_economics import prepare, _ref
from .observed_market import digest
from .campaign_economics import report

SCHEMA = "bakata-observed-campaign-assumptions-v1"
ALLOCATION = "exclusive-outcomes-v1"
FIELDS = {
    "schema", "identity", "observed_at", "observation_digest", "review_sha256",
    "currency", "unit", "assumption_ref", "reviewer_ref", "reviewed_at",
    "valid_until", "allocation", "losses", "plan", "scenarios", "evidence_refs",
}
LOSSES = {"failed_delivery_loss_minor", "return_loss_minor"}
EVIDENCE = LOSSES | {"retained_cost_allocation", "plan", "base", "stress"}


def prepare_campaign(snapshot, review, assumptions, *, now):
    """Recompute, never trust imported unit results or campaign metrics.

    The retained outcome excludes the unit return reserve, because failed
    delivery and return are explicit, mutually exclusive outcomes. All other
    unit charges must actually belong to a retained sale; loss inputs are the
    complete net incremental losses for their respective non-retained outcome
    before advertising and fixed test costs. The allocation is a declared
    assumption requiring separate review, not a verified accounting fact.
    """
    unit = prepare(snapshot, review, now=now)
    if type(assumptions) is not dict or set(assumptions) != FIELDS:
        raise ValueError("Campaign assumption contract")
    if (assumptions["schema"] != SCHEMA or assumptions["currency"] != "COP"
            or assumptions["unit"] != "minor-100-per-peso"
            or assumptions["allocation"] != ALLOCATION):
        raise ValueError("Explicit COP and exclusive outcome allocation required")
    for key in ("identity", "observed_at", "observation_digest", "review_sha256"):
        if assumptions[key] != unit[key]:
            raise ValueError("Campaign assumptions belong to another cost review or observation")
    _ref(assumptions["assumption_ref"])
    _ref(assumptions["reviewer_ref"])
    reviewed, until = assumptions["reviewed_at"], assumptions["valid_until"]
    if (type(reviewed) is not int or type(until) is not int
            or not unit["reviewed_at"] <= reviewed <= now < until <= unit["valid_until"]):
        raise ValueError("Campaign review validity")
    refs = assumptions["evidence_refs"]
    if type(refs) is not dict or set(refs) != EVIDENCE:
        raise ValueError("Explicit references for allocation, losses, plan and both mixes required")
    for ref in refs.values():
        _ref(ref)
    losses = assumptions["losses"]
    if type(losses) is not dict or set(losses) != LOSSES:
        raise ValueError("Explicit outcome losses required")
    if unit["missing_inputs"]:
        raise ValueError("Complete unit assumptions required for campaign scenarios")
    price = review["inputs"]["sale_price_minor"]["value"]
    reserve = review["inputs"]["return_reserve_minor"]["value"]
    # Reverse only the explicit return reserve from the existing engine's
    # total unit charges. Do not repeat its deduction or rounding formula.
    retained_cost = price - unit["contribution_minor"] - reserve
    campaign = report({
        "currency": "COP",
        "assumption_ref": assumptions["assumption_ref"],
        "costs": {"sale_price_minor": price, "retained_cost_minor": retained_cost, **losses},
        "plan": assumptions["plan"],
        "scenarios": assumptions["scenarios"],
    })
    return {
        "schema": "bakata-observed-campaign-preparation-v1",
        "identity": unit["identity"], "observed_at": unit["observed_at"],
        "observation_digest": unit["observation_digest"], "request_id": unit["request_id"],
        "review_sha256": unit["review_sha256"],
        "assumption_sha256": digest(json.dumps(assumptions, sort_keys=True, ensure_ascii=False,
                                                 separators=(",", ":"), allow_nan=False)),
        "prepared_at": now, "reviewed_at": reviewed, "valid_until": until,
        "currency": "COP", "unit": "minor-100-per-peso",
        "allocation": ALLOCATION, "return_reserve_excluded_minor": reserve,
        "unit_preparation": unit, "campaign": campaign,
        "status": ("blocked-by-assumptions" if campaign["status"] == "blocked-by-assumptions"
                   else "scenario-prepared"),
        "cost_evidence_authenticated": False, "campaign_assumptions_authenticated": False,
        "variant_verified": False, "latest_observation_verified": False,
        "market_equivalence_verified": False, "forecast_validated": False,
        "live_budget_enforced": False, "score": None, "eligible_for_test": False,
        "commercial_authorized": False, "spend_authorized": False,
        "dispatch_authorized": False, "woo_mutation": False,
    }
