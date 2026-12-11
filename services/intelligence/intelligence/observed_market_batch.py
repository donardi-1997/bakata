"""Bounded offline orchestration of the existing observed market collector.

No CLI, network client, credentials, scheduler, durable reservation or retry.
The injected searcher is a fixture seam, not authorization for live transport.
"""
from __future__ import annotations

from .observed_market import collect, validate, MAX_SOURCES
from .market_sources import by_name, USABLE
from .market_matching import tokens

MAX_CANDIDATES = 20
MAX_SEARCHES = MAX_CANDIDATES * MAX_SOURCES
SEARCH_KINDS = frozenset({"vtex-search", "shopify-suggest", "woocommerce-store-api"})


def prepare(snapshots, source_names, *, now, search_budget):
    """Validate the entire selection and worst-case adapter-call budget."""
    if (type(now) is not int or not isinstance(snapshots, (list, tuple))
            or not 1 <= len(snapshots) <= MAX_CANDIDATES):
        raise ValueError("batch selection")
    if (not isinstance(source_names, (list, tuple))
            or not 1 <= len(source_names) <= MAX_SOURCES
            or any(type(name) is not str for name in source_names)
            or len(set(source_names)) != len(source_names)):
        raise ValueError("sources")
    try:
        sources = [by_name(name) for name in source_names]
    except KeyError:
        raise ValueError("unknown source") from None
    if any(s.status != USABLE or s.kind not in SEARCH_KINDS
           or len(snapshots) > s.max_queries_per_run for s in sources):
        raise ValueError("source policy")
    planned = len(snapshots) * len(sources)
    if type(search_budget) is not int or not planned <= search_budget <= MAX_SEARCHES:
        raise ValueError("search budget")
    seen = set()
    for snapshot in snapshots:
        row = validate(snapshot, now)
        if snapshot["identity"] in seen or not " ".join(tokens(row["title"])[:6])[:100]:
            raise ValueError("duplicate identity or empty query")
        seen.add(snapshot["identity"])
    return {"schema": "bakata-observed-market-batch-plan-v1",
            "candidate_count": len(snapshots), "sources": list(source_names),
            "search_budget": search_budget, "planned_searches": planned,
            "dispatch_authorized": False, "spend_authorized": False}


def run(snapshots, source_names, *, now, search_budget, searcher):
    """Fixture-oriented batch, with no implicit replay after any non-ok outcome.

    Each slot is charged before entering the adapter. A blocked/error response
    is distinct from a valid empty response. An exception is unconfirmed;
    completed source receipts are retained in memory, never written here.
    """
    if not callable(searcher):
        raise ValueError("searcher")
    plan = prepare(snapshots, source_names, now=now, search_budget=search_budget)
    # Isolate validated inputs from mutation by a callback.
    snapshots = [dict(s) for s in snapshots]
    source_names = tuple(source_names)
    charged = 0
    stopped = False
    results = []
    for snapshot in snapshots:
        item = {"identity": snapshot["identity"], "request_id": snapshot["request_id"],
                "observed_at": snapshot["observed_at"],
                "observation_digest": snapshot["observation_digest"], "sources": []}
        for name in source_names:
            slot = {"source": name, "state": "not-attempted", "receipt": None}
            if not stopped:
                charged += 1
                try:
                    projection = collect(snapshot, [name], now=now, searcher=searcher)
                    receipt = projection["receipts"][0]
                    slot.update(state=receipt["status"], receipt=receipt)
                    if receipt["status"] != "ok":
                        stopped = True
                except Exception:
                    # No exception text, raw response, retry or fallback.
                    slot["state"] = "unconfirmed"
                    stopped = True
            item["sources"].append(slot)
        states = [slot["state"] for slot in item["sources"]]
        item["state"] = ("complete" if all(s == "ok" for s in states)
                         else "not-attempted" if all(s == "not-attempted" for s in states)
                         else "incomplete")
        results.append(item)
    return {"schema": "bakata-observed-market-batch-v1", "prepared_at": now,
            "plan": plan, "state": "stopped" if stopped else "complete",
            "charged_searches": charged, "not_attempted_searches": plan["planned_searches"]-charged,
            "results": results, "transport_verified": False, "coverage_verified": False,
            "persistence_authorized": False, "dispatch_authorized": False,
            "commercial_authorized": False, "spend_authorized": False}
