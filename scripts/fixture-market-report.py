"""Synthetic market projection for the PHP contract; never touches the network."""
import json
import os
import sqlite3
import sys
from contextlib import closing

from intelligence.market_adapters import MarketListing  # noqa: F401  (import check)
from intelligence.market_economics import Costs
from intelligence.market_publish import encode, project
from intelligence.market_run import run
from intelligence.market_sources import MarketSource
from intelligence.market_store import open_store
from intelligence.store_probe import PoliteFetcher, Response

if os.environ.get("BAKATA_CI_FIXTURES") != "1":
    raise SystemExit("CI fixture required")
source = MarketSource("fixture-shop", "shop.example.co", "shopify-catalog", "usable", "fixture", "2026-12-01", max_queries_per_run=4)
page = {"products": [
    {"id": 1, "title": "Termo acero inoxidable 500 ml <script>x</script>", "handle": "termo", "vendor": "Vendedor A",
     "variants": [{"price": "45000.00", "available": True, "barcode": "660902607495"}]},
    {"id": 2, "title": "Termo acero inoxidable 500ml negro", "handle": "termo-negro",
     "variants": [{"price": "52000.00", "available": True}]}]}


def web(url, timeout):
    if url == "https://shop.example.co/products.json?limit=250&page=1":
        return Response(200, "application/json", json.dumps(page).encode())
    return Response(404, "text/plain", b"")


candidates = [{"id": "BK-CAND-901", "name": "Termo acero inoxidable 500 ml", "category": None, "priority": "alta",
               "dropi_id": None, "bakata_price_minor": None},
              {"id": "BK-CAND-902", "name": "Termo acero inoxidable 500 ml", "category": None, "priority": "alta",
               "dropi_id": None, "bakata_price_minor": None},
              {"id": "BK-CAND-903", "name": "Silla ergonómica", "category": None, "priority": "baja",
               "dropi_id": None, "bakata_price_minor": None}]
costs = {"BK-CAND-902": Costs(2000000, 1000000, 0, 100000, 400)}
fetcher = PoliteFetcher(open=web, clock=lambda: 0.0, sleep=lambda s: None)
with closing(open_store(":memory:")) as db:
    dropi = {"BK-CAND-901": {"status": "fresh", "dropi_id": "2213796", "captured_at": "2026-12-01T00:00:00+00:00",
                             "sku": "X", "base_price_minor": 1500000, "suggested_price_minor": None, "simple_stock": 12},
             "BK-CAND-902": {"status": "stale", "dropi_id": "347022", "base_price_minor": 900000, "simple_stock": 3},
             "BK-CAND-903": {"status": "no_dropi_id"}}
    report = run(db, candidates, [source], fetcher, costs, dropi=dropi)
sys.stdout.buffer.write(encode(project(report)))
