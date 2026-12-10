"""One bounded commercial-funnel evaluation over the persistent Dropi bridge.

Orchestrates existing deterministic stages: catalog quality, BIF screening,
the versioned recommendation policy and an explainable merged ranking. It
never authorizes a sale, publishes a product or contacts the provider.
"""
import argparse
import json
import os
from pathlib import Path
import time

from . import catalog_quality
from .bif_filter import FilterPolicy, screen_bridge
from .market_dropi import catalog_candidates
from .recommendation_policy import (DEFAULT_POLICY, digest, from_bridge,
                                    policy as check_policy)

SCHEMA = "bakata-commercial-funnel-v1"
MAX_CANDIDATES = 20
STATE_ORDER = {"ranked": 0, "uncertain": 1, "blocked": 2}


def evaluate(path, store, *, now, inputs=None, limit=60, offset=0):
    """Merge stages by stable product reference; mismatched inventories fail."""
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Explicit UTC epoch required")
    reviewed = check_policy(DEFAULT_POLICY)
    market = catalog_candidates(Path(path), store, limit=limit, offset=offset)
    quality = catalog_quality.report(market, now=now)
    screening = screen_bridge(path, store, now=now, policy=FilterPolicy(),
                              limit=limit, offset=offset)
    decisions = {decision.candidate_id: decision for decision in screening.decisions}
    results = from_bridge(path, store, now=now, inputs=inputs, limit=limit, offset=offset)
    by_ref = {result["product_ref"]: result for result in results}
    if len(decisions) != len(market) or len(by_ref) != len(market):
        raise ValueError("Stage inventory mismatch")
    candidates = []
    for row in market:
        reference = row["id"]
        decision, result = decisions.get(reference), by_ref.get(reference)
        if decision is None or result is None:
            raise ValueError("Stage inventory mismatch")
        candidates.append({
            "product_ref": reference, "title": row["name"], "category": row["category"],
            "stock_reported": row["supplier_stock_reported"],
            "base_price_reported": row["supplier_base_price_reported"],
            "screening_state": decision.state,
            "screening_reasons": list(decision.reasons),
            "policy_state": result["state"], "policy_band": result["band"],
            "policy_total": result["total"],
            "margin_bps": result["economics"].get("margin_bps"),
            "max_cpa_minor": result["economics"].get("max_cpa_minor"),
            "break_even_price_minor": result["economics"].get("break_even_price_minor"),
            "blockers": result["blockers"], "missing": result["missing"],
        })
    candidates.sort(key=lambda item: (STATE_ORDER[item["policy_state"]],
                                      -(item["policy_total"] or 0), item["product_ref"]))
    states = {name: sum(1 for item in candidates if item["policy_state"] == name)
              for name in STATE_ORDER}
    bands = {band["label"]: sum(1 for item in candidates if item["policy_band"] == band["label"])
             for band in reviewed["bands"]}
    bands["unclassified"] = sum(1 for item in candidates if item["policy_band"] is None)
    return {
        "schema": SCHEMA, "as_of": now, "store_id": store,
        "quality": {key: quality[key] for key in
                    ("identities", "stock", "missing", "unresolved_type",
                     "distinct_categories", "stale", "future", "source_digest")},
        "screening": screening.summary(),
        "policy": {"version": results[0]["policy_version"] if results else reviewed["version"],
                   "sha256": results[0]["policy_sha256"] if results else digest(reviewed),
                   "counts": {"states": states, "bands": bands}},
        "candidates": candidates[:MAX_CANDIDATES],
        "selection_ready": sum(1 for item in candidates if item["policy_band"] in
                               ("priority-candidate", "validation-candidate")),
        "coverage_verified": False, "commercial_authorized": False,
        "provider_queries": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", required=True, type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    inputs = None
    if args.inputs is not None:
        inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
    view = evaluate(args.bridge, args.store, now=int(time.time()), inputs=inputs,
                    limit=args.limit, offset=args.offset)
    print(json.dumps({key: view[key] for key in
                      ("schema", "as_of", "store_id", "policy", "selection_ready",
                       "coverage_verified", "commercial_authorized", "provider_queries")},
                     sort_keys=True))


if __name__ == "__main__":
    main()
