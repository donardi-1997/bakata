"""Advisory market-change triage; never schedules inference or approves a product."""
from __future__ import annotations

from dataclasses import dataclass
import re

SCHEMA = "bakata-market-triage-v1"


@dataclass(frozen=True)
class TriagePolicy:
    price_threshold_bps: int = 500
    shortlist_limit: int = 10

    def __post_init__(self):
        if type(self.price_threshold_bps) is not int or not 1 <= self.price_threshold_bps <= 10000:
            raise ValueError("Invalid price-change threshold")
        if type(self.shortlist_limit) is not int or not 1 <= self.shortlist_limit <= 20:
            raise ValueError("Invalid advisory shortlist limit")


def price_change_bps(previous, listing):
    """Absolute known-to-known price change; floor in bps, never compare currencies."""
    if (previous is None or type(previous[0]) is not int or previous[0] <= 0
            or type(listing.price_minor) is not int or listing.price_minor <= 0
            or listing.currency is None or listing.currency != previous[3]):
        return None
    return abs(listing.price_minor - previous[0]) * 10000 // previous[0]


def triage(candidates, *, policy=None):
    """Use current report facts, not a substitute for the BIF/approval gates.

    The shortlist is an advisory request for review, not a model dispatch list.
    Monitor means no qualifying current signal, not that prior analysis is valid.
    """
    policy = TriagePolicy() if policy is None else policy
    if type(policy) is not TriagePolicy or type(candidates) is not list or len(candidates) > 60:
        raise ValueError("Bounded versioned market triage required")
    ids = [c["id"] for c in candidates]
    if any(type(i) is not str or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", i) for i in ids) or len(ids) != len(set(ids)):
        raise ValueError("Invalid or duplicate candidate identity")
    items = []
    eligible = []
    for c in candidates:
        listings, economics = c["listings"], c["economics"]
        signals = []
        if any(l.get("first_observed") is True for l in listings):
            signals.append("first-observed-listing")
        if any(type(l.get("absolute_price_change_bps")) is int
               and l["absolute_price_change_bps"] >= policy.price_threshold_bps for l in listings):
            signals.append("material-price-change")
        if any(l.get("availability_changed") is True for l in listings):
            signals.append("availability-change")

        reasons = []
        if not c["searches"] or any(s != "ok" for s in c["searches"].values()):
            reasons.append("incomplete-source-results")
        if not listings or not economics["market"]:
            reasons.append("market-price-evidence-missing")
        if economics["missing_inputs"] or not economics["scenarios"]:
            reasons.append("economic-inputs-incomplete")
        if any(l.get("currency") != "COP" for l in listings if l["price_minor"] is not None):
            reasons.append("price-currency-not-cop")
        if not any(l["state"] == "confirmed" and l["available"] is True
                   and l.get("currency") == "COP" and type(l["price_minor"]) is int
                   and l["price_minor"] > 0 for l in listings):
            reasons.append("confirmed-available-priced-match-missing")
        if c.get("dropi_id") is not None and (c.get("dropi") or {}).get("status") != "fresh":
            reasons.append("supplier-evidence-not-fresh")
        contribution = ((economics["scenarios"] or {}).get("median") or {}).get("contribution_minor")
        if type(contribution) is not int:
            reasons.append("contribution-unknown")

        if reasons:
            state = "evidence-review"
        elif contribution <= 0:
            state, reasons = "below-policy", ["nonpositive-contribution"]
        elif not signals:
            state, reasons = "monitor", ["no-qualifying-current-market-signal"]
        else:
            state, reasons = "eligible", ["positive-scenario-and-current-market-signal"]
            eligible.append((c["id"], len(signals), contribution))
        items.append({"candidate_id": c["id"], "state": state, "reasons": reasons, "signals": signals})

    # Stable operational ordering, not a global profitability or demand ranking.
    eligible.sort(key=lambda row: (-row[1], -row[2], row[0]))
    shortlist = [row[0] for row in eligible[:policy.shortlist_limit]]
    selected = set(shortlist)
    counts = dict.fromkeys(("evidence-review", "below-policy", "monitor", "candidate-for-review", "budget-deferred"), 0)
    for item in items:
        if item["state"] == "eligible":
            item["state"] = "candidate-for-review" if item["candidate_id"] in selected else "budget-deferred"
        counts[item["state"]] += 1
    return {"schema": SCHEMA, "policy": {"price_threshold_bps": policy.price_threshold_bps,
            "shortlist_limit": policy.shortlist_limit}, "scope": "current-market-candidate-page",
            "counts": counts, "shortlist": shortlist, "items": sorted(items, key=lambda i: i["candidate_id"]),
            "coverage_verified": False, "analysis_history_verified": False,
            "commercial_authorized": False, "model_dispatch_authorized": False, "model_calls": 0}
