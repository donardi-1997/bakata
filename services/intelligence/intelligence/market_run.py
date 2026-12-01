"""Weekly market intelligence run: search, match, price, flag changes, report.

Reads candidates (Dropi research file) and optional reviewed costs (CSV), queries
the ``usable`` sources in ``market_sources`` at low volume, stores receipts and
listings in SQLite, and writes a report answering, per candidate and only with
available evidence: competition, market price, availability, changes, and unit
economics (when costs exist). Unknown inputs remain unknown.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from .market_adapters import fetch_catalog, search
from .market_economics import Costs, evaluate, saturation
from .market_sources import SOURCES, usable
from .market_store import (begin_run, finish_run, open_store, previous_observation, record_match,
                           record_search)
from .market_matching import CONFIRMED, PROBABLE, match, tokens
from .store_probe import PoliteFetcher

PRIORITY = {"alta": 0, "media": 1, "baja": 2}


def load_candidates(path: Path, limit: int) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else next(v for v in data.values() if isinstance(v, list))
    rows = []
    for item in items:
        name = item.get("suggested_commercial_name") or item.get("original_name")
        if not isinstance(name, str) or not tokens(name):
            continue
        rows.append({"id": str(item["internal_id"]), "name": name.strip(), "category": item.get("category"),
                     "priority": item.get("commercial_priority"), "dropi_id": item.get("provider_product_id"),
                     "bakata_price_minor": item["existing_bakata_price_cop"] * 100
                     if isinstance(item.get("existing_bakata_price_cop"), int) else None})
    rows.sort(key=lambda r: (PRIORITY.get(r["priority"], 3), r["id"]))
    return rows[:limit]


def load_costs(path: Path | None) -> dict[str, Costs]:
    """CSV: candidate_id,supplier_cost_cop,shipping_cop,fixed_fee_cop,return_reserve_cop,variable_fee_bps."""
    if path is None:
        return {}
    costs = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            def cop(key):
                value = (row.get(key) or "").strip()
                return int(value) * 100 if value.isdigit() else None
            costs[row["candidate_id"].strip()] = Costs(cop("supplier_cost_cop"), cop("shipping_cop"),
                                                      cop("fixed_fee_cop") or 0, cop("return_reserve_cop") or 0,
                                                      int(row.get("variable_fee_bps") or 0))
    return costs


def query_for(name: str) -> str:
    return " ".join(tokens(name)[:6])


def run(db, candidates, sources, fetcher, costs) -> dict:
    run_id = begin_run(db, [s.source for s in sources], len(candidates))
    status = "failed"
    try:
        catalogs, catalog_status = [], {}
        for source in [s for s in sources if s.kind == "shopify-catalog"]:
            pages = fetch_catalog(source, fetcher)
            for page in pages:
                record_search(db, run_id, page)
                catalogs.extend(page.listings)
            catalog_status[source.source] = pages[-1].status if pages else "empty"
        report = []
        for candidate in candidates:
            query = query_for(candidate["name"])
            matched, rejected, searches = [], 0, dict(catalog_status)
            found = []
            for source in [s for s in sources if s.kind != "shopify-catalog"]:
                result = search(source, query, fetcher)
                record_search(db, run_id, result)
                searches[source.source] = result.status
                found.extend((listing, True) for listing in result.listings)
            found.extend((listing, False) for listing in catalogs)
            for listing, from_search in found:
                    decision = match(candidate["name"], listing.title, listing_gtin=listing.gtin)
                    if from_search or decision.score >= 0.45:
                        record_match(db, run_id, candidate["id"], listing.source, listing.external_id, decision)
                    if decision.state not in (CONFIRMED, PROBABLE):
                        rejected += from_search or decision.score >= 0.45
                        continue
                    previous = previous_observation(db, run_id, listing.source, listing.external_id)
                    change = None
                    if previous and previous[0] and listing.price_minor and previous[0] != listing.price_minor:
                        change = round(100 * (listing.price_minor - previous[0]) / previous[0], 1)
                    matched.append({"state": decision.state, "score": decision.score, "source": listing.source,
                                    "title": listing.title, "url": listing.url, "seller": listing.seller,
                                    "brand": listing.brand, "gtin": listing.gtin, "price_minor": listing.price_minor,
                                    "list_price_minor": listing.list_price_minor, "available": listing.available,
                                    "stock_reported": listing.stock_reported, "price_change_pct": change,
                                    "availability_changed": bool(previous and previous[1] is not None
                                                                 and listing.available is not None
                                                                 and bool(previous[1]) != listing.available)})
            prices = [m["price_minor"] for m in matched if m["price_minor"] and m["available"] is not False]
            sellers = {(m["source"], m["seller"]) for m in matched if m["seller"]} or {m["source"] for m in matched}
            economics = evaluate(prices, costs.get(candidate["id"], Costs()))
            report.append({**candidate, "query": query, "searches": searches,
                           "matched": len(matched), "confirmed": sum(m["state"] == CONFIRMED for m in matched),
                           "rejected_similar": rejected,
                           "sources_with_match": len({m["source"] for m in matched}),
                           "competition": saturation(len(matched), len(sellers), len({m["source"] for m in matched})),
                           "economics": economics, "listings": matched})
        status = "completed"
        return {"run_id": run_id, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "sources": [s.source for s in sources],
                "blocked_sources": [{"source": s.source, "status": s.status, "reason": s.reason}
                                    for s in SOURCES if s.status != "usable"],
                "candidates": report}
    finally:
        finish_run(db, run_id, status)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--candidates", required=True, type=Path)
    parser.add_argument("--costs", type=Path)
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--sources", nargs="*", help="Subset of usable source names")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 60:
        parser.error("Limit must be 1-60 candidates per run")
    sources = [s for s in usable() if not args.sources or s.source in args.sources]
    if args.limit > min(s.max_queries_per_run for s in sources if s.kind != "shopify-catalog"):
        parser.error("More candidates than a search source allows per run")
    fetcher = PoliteFetcher(min_interval=max(s.min_interval_s for s in sources),
                            max_requests=max(s.max_queries_per_run for s in sources) + 2)
    db = open_store(args.db)
    try:
        report = run(db, load_candidates(args.candidates, args.limit), sources, fetcher, load_costs(args.costs))
    finally:
        db.close()
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_id": report["run_id"], "candidates": len(report["candidates"])}), file=sys.stderr)


if __name__ == "__main__":
    main()
