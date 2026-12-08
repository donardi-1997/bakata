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

from contextlib import closing
import sqlite3

from .market_adapters import enrich_from_json_ld, fetch_catalog, search
from .acquisition_metrics import AcquisitionMetrics
from .market_triage import price_change_bps, triage

JSON_LD_PER_SOURCE = 10  # product-page reads per source and run, only for probable pairs without GTIN
from .market_economics import Costs, evaluate, saturation
from .market_dropi import (catalog_candidates as load_bridge_candidates, load as load_dropi,
                           market_to_base_ratio)
from .market_ingest import evidence_ref, ingest_candidates, ingest_listings, registry, utc_now
from .market_sources import SOURCES, usable
from .market_store import (approved_pairs, begin_run, finish_run, open_store, previous_listing, observation_delta, queue_review,
                           record_match, record_search)
from .market_matching import CONFIRMED, PROBABLE, Match, match, tokens
from .storage import CommercialStore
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


def _ingest(db, commercial, reg, run_id, started, candidates, pairs, first_seen) -> dict:
    """Store candidates and matched listings in CommercialStore and queue pairs for review."""
    now = utc_now()
    candidate_keys = ingest_candidates(commercial, reg, candidates, started)
    by_source: dict[str, list] = {}
    for _, listing, _, _ in pairs:
        by_source.setdefault(listing.source, []).append(listing)
    listing_keys = {}
    for source, listings in by_source.items():
        at, url = first_seen[source]
        for external_id, key in ingest_listings(commercial, reg, source, url, listings, at, now).items():
            listing_keys[(source, external_id)] = key
    queued = 0
    for candidate_id, listing, decision, ref in pairs:
        key = listing_keys.get((listing.source, listing.external_id))
        if key is not None:
            queue_review(db, run_id, candidate_id, listing, candidate_keys[candidate_id], key, decision, ref)
            queued += 1
    return {"candidates": len(candidate_keys), "listings": len(listing_keys), "queued_for_review": queued}


def run(db, candidates, sources, fetcher, costs, commercial=None, dropi=None) -> dict:
    run_id = begin_run(db, [s.source for s in sources], len(candidates))
    started = utc_now()
    status = "failed"
    reviewed = approved_pairs(db)
    pairs, first_seen = [], {}
    enriched_budget, enriched_cache = {}, {}
    metrics = AcquisitionMetrics(fetcher)
    fetcher = metrics

    def archive_result(result):
        record_search(db, run_id, result)
        metrics.record_result(result)

    def seen(result):
        if result.status == "ok" and result.source not in first_seen:
            first_seen[result.source] = (utc_now(), result.url)

    try:
        catalogs, catalog_status = [], {}
        for source in [s for s in sources if s.kind == "shopify-catalog"]:
            pages = fetch_catalog(source, fetcher)
            for page in pages:
                archive_result(page)
                seen(page)
                catalogs.extend((listing, evidence_ref(page)) for listing in page.listings)
            # Do not hide an earlier failed/filtered page behind a later successful page.
            catalog_status[source.source] = next((page.status for page in pages if page.status != "ok"),
                                                 "ok" if pages else "empty")
        report = []
        for candidate in candidates:
            query = query_for(candidate["name"])
            matched, rejected, searches = [], 0, dict(catalog_status)
            found = []
            for source in [s for s in sources if s.kind != "shopify-catalog"]:
                result = search(source, query, fetcher)
                archive_result(result)
                seen(result)
                searches[source.source] = result.status
                found.extend((listing, True, evidence_ref(result)) for listing in result.listings)
            found.extend((listing, False, ref) for listing, ref in catalogs)
            for listing, from_search, ref in found:
                    decision = match(candidate["name"], listing.title, listing_gtin=listing.gtin)
                    if (candidate["id"], listing.source, listing.external_id) in reviewed:
                        # Human-approved equivalence recorded via CommercialStore.record_equivalence.
                        decision = Match(CONFIRMED, 1.0, ("reviewed_equivalence",))
                    if from_search or decision.score >= 0.45:
                        record_match(db, run_id, candidate["id"], listing.source, listing.external_id, decision)
                    if decision.state not in (CONFIRMED, PROBABLE):
                        rejected += from_search or decision.score >= 0.45
                        continue
                    if listing.gtin is None and enriched_budget.get(listing.source, 0) < JSON_LD_PER_SOURCE:
                        key = (listing.source, listing.external_id)
                        if key not in enriched_cache:
                            enriched_budget[listing.source] = enriched_budget.get(listing.source, 0) + 1
                            page_result, enriched_cache[key] = enrich_from_json_ld(listing, fetcher)
                            archive_result(page_result)
                        listing = enriched_cache[key]
                        decision = match(candidate["name"], listing.title, listing_gtin=listing.gtin) \
                            if decision.reasons != ("reviewed_equivalence",) else decision
                    pairs.append((candidate["id"], listing, decision, ref))
                    previous = previous_listing(db, run_id, listing.source, listing.external_id)
                    change = None
                    if (previous and previous[0] and listing.price_minor and previous[0] != listing.price_minor
                            and listing.currency is not None and listing.currency == previous[3]):
                        change = round(100 * (listing.price_minor - previous[0]) / previous[0], 1)
                    matched.append({"state": decision.state, "score": decision.score, "source": listing.source,
                                    "title": listing.title, "url": listing.url, "seller": listing.seller,
                                    "brand": listing.brand, "gtin": listing.gtin, "price_minor": listing.price_minor,
                                    "list_price_minor": listing.list_price_minor, "available": listing.available,
                                    "stock_reported": listing.stock_reported, "price_change_pct": change,
                                    "currency": listing.currency, "first_observed": previous is None,
                                    "absolute_price_change_bps": price_change_bps(previous, listing),
                                    "availability_changed": bool(previous and previous[1] is not None
                                                                 and listing.available is not None
                                                                 and bool(previous[1]) != listing.available)})
            prices = [m["price_minor"] for m in matched if m["price_minor"] and m["available"] is not False]
            sellers = {(m["source"], m["seller"]) for m in matched if m["seller"]} or {m["source"] for m in matched}
            economics = evaluate(prices, costs.get(candidate["id"], Costs()))
            dropi_facts = (dropi or {}).get(candidate["id"], {"status": "not_loaded"})
            median = economics["market"]["median"] if economics["market"] else None
            report.append({**candidate, "query": query, "searches": searches,
                           "dropi": dropi_facts, "market_to_base_ratio": market_to_base_ratio(median, dropi_facts),
                           "matched": len(matched), "confirmed": sum(m["state"] == CONFIRMED for m in matched),
                           "rejected_similar": rejected,
                           "sources_with_match": len({m["source"] for m in matched}),
                           "competition": saturation(len(matched), len(sellers), len({m["source"] for m in matched})),
                           "economics": economics, "listings": matched})
        archive = None
        if commercial is not None:
            archive = _ingest(db, commercial, registry(sources, started), run_id, started, candidates, pairs, first_seen)
        delta = observation_delta(db, run_id)
        review_triage = triage(report)
        acquisition = metrics.summary(unique_observed=delta["total"]["observed"])
        status = "completed"
        return {"run_id": run_id, "observation_delta": delta, "acquisition_metrics": acquisition, "review_triage": review_triage, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "commercial_archive": archive,
                "sources": [s.source for s in sources],
                "blocked_sources": [{"source": s.source, "status": s.status, "reason": s.reason}
                                    for s in SOURCES if s.status != "usable"],
                "candidates": report}
    finally:
        finish_run(db, run_id, status)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--candidates", type=Path,
                        help="Optional legacy candidate JSON; omit to read the bridge archive directly")
    parser.add_argument("--costs", type=Path)
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--sources", nargs="*", help="Subset of usable source names")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--commercial-db", help="Existing or new CommercialStore archive for provenance and reviews")
    parser.add_argument("--dropi-bridge", type=Path, help="Existing Dropify bridge archive (read-only)")
    parser.add_argument("--dropi-store", help="Dropi store id inside the bridge archive")
    parser.add_argument("--bridge-offset", type=int, default=0,
                        help="Candidate page offset when reading directly from --dropi-bridge")
    args = parser.parse_args(argv)
    if bool(args.dropi_bridge) != bool(args.dropi_store):
        parser.error("--dropi-bridge and --dropi-store go together")
    if args.candidates is None and not args.dropi_bridge:
        parser.error("Provide --candidates or an existing --dropi-bridge with --dropi-store")
    if args.candidates is not None and args.bridge_offset != 0:
        parser.error("--bridge-offset only applies when candidates come from the bridge archive")
    if args.candidates is None and args.commercial_db:
        parser.error("Direct bridge candidates cannot be attributed to the legacy authorized-CSV source")
    if not 1 <= args.limit <= 60:
        parser.error("Limit must be 1-60 candidates per run")
    sources = [s for s in usable() if not args.sources or s.source in args.sources]
    if args.limit > min(s.max_queries_per_run for s in sources if s.kind != "shopify-catalog"):
        parser.error("More candidates than a search source allows per run")
    fetcher = PoliteFetcher(min_interval=max(s.min_interval_s for s in sources),
                            max_requests=max(s.max_queries_per_run for s in sources) + 2)
    candidates = (load_candidates(args.candidates, args.limit) if args.candidates is not None
                  else load_bridge_candidates(args.dropi_bridge, args.dropi_store,
                                              limit=args.limit, offset=args.bridge_offset))
    if not candidates:
        parser.error("No candidates in the selected page")
    costs = load_costs(args.costs)
    dropi = load_dropi(args.dropi_bridge, args.dropi_store, candidates) if args.dropi_bridge else None
    db = open_store(args.db)
    try:
        if args.commercial_db:
            with closing(sqlite3.connect(args.commercial_db, timeout=5)) as cdb:
                report = run(db, candidates, sources, fetcher, costs, CommercialStore(cdb), dropi)
        else:
            report = run(db, candidates, sources, fetcher, costs, dropi=dropi)
    finally:
        db.close()
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_id": report["run_id"], "candidates": len(report["candidates"])}), file=sys.stderr)


if __name__ == "__main__":
    main()
