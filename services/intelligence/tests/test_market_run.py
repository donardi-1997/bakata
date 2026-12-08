import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from intelligence.market_adapters import (fetch_catalog, parse_shopify, parse_vtex, parse_woocommerce, search,
                                          search_url)
from intelligence.dropify_bridge import BridgeArchive
from intelligence.market_dropi import catalog_candidates
from intelligence.market_report import render
from intelligence.market_economics import Costs, evaluate, quantiles, saturation
from intelligence.market_run import load_costs, main as market_main, run
from intelligence.market_sources import MarketSource, SOURCES, usable, by_name
from intelligence.market_store import open_store
from intelligence.store_probe import PoliteFetcher, Response

VTEX = MarketSource("vt", "vt.example.co", "vtex-search", "usable", "fixture", "2026-12-01")
SHOP = MarketSource("sh", "sh.example.co", "shopify-suggest", "usable", "fixture", "2026-12-01")
WOO = MarketSource("wo", "wo.example.co", "woocommerce-store-api", "usable", "fixture", "2026-12-01")


def vtex_product(pid, name, price, ean="660902607495", available=True):
    return {"productId": pid, "productName": name, "brand": "Cliff",
            "link": f"https://vt.example.co/{pid}/p",
            "items": [{"ean": ean, "sellers": [{"sellerName": "VT", "commertialOffer":
                      {"Price": price, "ListPrice": price + 1000, "AvailableQuantity": 3, "IsAvailable": available}}]}]}


def shop_payload(*products):
    return {"resources": {"results": {"products": list(products)}}}


class Web:
    def __init__(self):
        self.routes = {}

    def __call__(self, url, timeout):
        body = self.routes.get(url)
        if body is None:
            return Response(404, "text/plain", b"")
        return Response(200, "application/json", json.dumps(body).encode())


def fetcher(web):
    return PoliteFetcher(open=web, clock=lambda: 0.0, sleep=lambda s: None, max_requests=50)


class AdapterTests(unittest.TestCase):
    def test_vtex_prefers_available_lowest_offer_and_valid_gtin(self):
        p = vtex_product("1", "Termo Acero 500 ml", 25600.0)
        p["items"].append({"ean": "bad", "sellers": [{"commertialOffer": {"Price": 20000.0, "IsAvailable": False}}]})
        row = parse_vtex(VTEX, [p])[0]
        self.assertEqual((row.price_minor, row.available, row.gtin), (2560000, True, "00660902607495"))
        self.assertEqual(row.list_price_minor, 2660000)
        self.assertEqual(row.url, "https://vt.example.co/1/p")

    def test_vtex_foreign_link_dropped(self):
        p = vtex_product("1", "X", 1.0)
        p["link"] = "https://evil.example.com/x"
        self.assertEqual(parse_vtex(VTEX, [p]), [])

    def test_shopify_price_range_is_not_a_price(self):
        rows = parse_shopify(SHOP, shop_payload(
            {"id": 1, "title": "Termo", "url": "/products/termo?_pos=1", "price_min": "47691.00",
             "price_max": "47691.00", "vendor": "TECNOHOGAR", "available": True},
            {"id": 2, "title": "Kit", "url": "/products/kit", "price_min": "10000.00", "price_max": "30000.00"}))
        self.assertEqual(rows[0].price_minor, 4769100)
        self.assertEqual(rows[0].url, "https://sh.example.co/products/termo")
        self.assertEqual(rows[0].seller, "TECNOHOGAR")
        self.assertIsNone(rows[1].price_minor)

    def test_woocommerce_requires_minor_units_and_simple_price(self):
        rows = parse_woocommerce(WOO, [
            {"id": 5, "name": "Termo", "permalink": "https://wo.example.co/p/termo", "type": "simple", "is_in_stock": True,
             "prices": {"price": "5990000", "regular_price": "6990000", "currency_code": "COP", "currency_minor_unit": 2}},
            {"id": 6, "name": "Var", "permalink": "https://wo.example.co/p/var", "type": "variable",
             "prices": {"price": "100", "currency_code": "COP", "currency_minor_unit": 2, "price_range": {}}}])
        self.assertEqual((rows[0].price_minor, rows[0].list_price_minor), (5990000, 6990000))
        self.assertIsNone(rows[1].price_minor)

    def test_structured_registry_and_operation_gate(self):
        from intelligence.market_adapters import ADAPTERS, adapter_for
        self.assertEqual(set(ADAPTERS), {"vtex-search", "shopify-suggest", "woocommerce-store-api", "shopify-catalog"})
        self.assertEqual(adapter_for(SHOP, "search").collection_path, ("resources", "results", "products"))
        from unittest.mock import Mock
        transport = Mock()
        for source in (CAT, by_name("olimpica"), by_name("falabella")):
            with self.assertRaises(ValueError):
                search(source, "termo", transport)
        transport.get.assert_not_called()

    def test_empty_distinct_from_structural_drift(self):
        from unittest.mock import Mock
        for source, valid_empty in ((VTEX, []), (WOO, []), (SHOP, shop_payload())):
            transport = Mock()
            transport.get.return_value = Response(200, "application/json", json.dumps(valid_empty).encode())
            self.assertEqual(search(source, "termo", transport).status, "ok")
            transport.get.return_value = Response(200, "application/json", b'{"unexpected":[]}')
            self.assertEqual(search(source, "termo", transport).status, "unparseable")
            self.assertEqual(transport.get.call_count, 2)
        transport = Mock()
        transport.get.return_value = Response(200, "application/json", b'[{}]')
        self.assertEqual(search(VTEX, "termo", transport).status, "unparseable")
        transport.get.assert_called_once()

    def test_invalid_json_media_duplicate_keys_and_nonfinite(self):
        from unittest.mock import Mock
        for mime, body in (("text/html", b'[]'),
                           ("application/json", b'{"resources":{"results":{"products":[],"products":[]}}}'),
                           ("application/json", b'{"resources":{"results":{"products":[NaN]}}}')):
            transport = Mock()
            transport.get.return_value = Response(200, mime, body)
            self.assertEqual(search(SHOP, "termo", transport).status, "unparseable")
            transport.get.assert_called_once()

    def test_conflicting_identity_and_blocked_http_no_fallback(self):
        from unittest.mock import Mock
        transport = Mock()
        payload = [vtex_product("1", "Termo", 1000), vtex_product("1", "Termo", 2000)]
        transport.get.return_value = Response(200, "application/json", json.dumps(payload).encode())
        result = search(VTEX, "termo", transport)
        self.assertEqual((result.status, result.listings), ("unparseable", ()))
        transport.get.assert_called_once()
        transport.reset_mock()
        payload = [vtex_product("1", "Termo", 1000), vtex_product("1", "Termo", 1000)]
        transport.get.return_value = Response(200, "application/json", json.dumps(payload).encode())
        result = search(VTEX, "termo", transport)
        self.assertEqual((result.status, len(result.listings)), ("ok", 1))
        self.assertEqual(result.listings[0].price_minor, 100000)
        transport.get.assert_called_once()
        for status in (401, 403, 429):
            transport.reset_mock()
            transport.get.return_value = Response(status, "text/html", b'blocked')
            result = search(VTEX, "termo", transport)
            self.assertEqual((result.status, result.listings), ("blocked", ()))
            transport.get.assert_called_once()

    def test_search_url_encodes_query_and_robots_block_is_recorded(self):
        self.assertIn("ft=termo%20acero", search_url(VTEX, "termo acero"))
        web = Web()
        web.routes["https://vt.example.co/robots.txt"] = None
        f = PoliteFetcher(open=lambda u, t: Response(200, "text/plain", b"User-agent: *\nDisallow: /api/\n")
                          if u.endswith("robots.txt") else Response(500, "", b""), clock=lambda: 0.0, sleep=lambda s: None)
        result = search(VTEX, "termo", f)
        self.assertEqual((result.status, result.listings), ("blocked", ()))


CAT = MarketSource("ct", "ct.example.co", "shopify-catalog", "usable", "fixture", "2026-12-01", max_queries_per_run=4)


class CatalogTests(unittest.TestCase):
    def test_catalog_variants_barcode_and_short_page_stop(self):
        page = {"products": [
            {"id": 1, "title": "Termo acero inoxidable 500ml", "handle": "termo-500", "vendor": "X",
             "variants": [{"price": "47691.00", "barcode": "660902607495", "available": True, "compare_at_price": "59900.00"},
                          {"price": "47691.00", "barcode": "660902607495", "available": False}]},
            {"id": 2, "title": "Kit", "handle": "kit", "variants": [{"price": "10000.00"}, {"price": "20000.00"}]}]}
        web = Web()
        web.routes["https://ct.example.co/products.json?limit=250&page=1"] = page
        results = fetch_catalog(CAT, fetcher(web))
        self.assertEqual(len(results), 1)  # short page: no second request
        first, kit = results[0].listings
        self.assertEqual((first.price_minor, first.list_price_minor, first.gtin, first.available),
                         (4769100, 5990000, "00660902607495", True))
        self.assertEqual(first.url, "https://ct.example.co/products/termo-500")
        self.assertIsNone(kit.price_minor)

    def test_filtered_full_page_does_not_stop_catalogue(self):
        web = Web()
        prefix = "https://ct.example.co/products.json?limit=250&page="
        web.routes[prefix + "1"] = {"products": [{}] * 250}
        web.routes[prefix + "2"] = {"products": [
            {"id": 9, "title": "Termo", "handle": "termo", "variants": []}]}
        result = fetch_catalog(CAT, fetcher(web))
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].listings, ())
        self.assertEqual(result[0].status, "unparseable")
        self.assertEqual(result[1].listings[0].external_id, "9")

    def test_invalid_catalogue_shape_not_successful_empty_page(self):
        prefix = "https://ct.example.co/products.json?limit=250&page="
        for payload in ({}, {"products": {}}, {"products": [{}] * 251}):
            web = Web()
            web.routes[prefix + "1"] = payload
            result = fetch_catalog(CAT, fetcher(web))
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].status, "unparseable")
            self.assertEqual(result[0].listings, ())

    def test_catalogue_respects_source_page_budget(self):
        from dataclasses import replace
        web = Web()
        prefix = "https://ct.example.co/products.json?limit=250&page="
        web.routes[prefix + "1"] = {"products": [{}] * 250}
        self.assertEqual(len(fetch_catalog(replace(CAT, max_queries_per_run=1), fetcher(web))), 1)
        with self.assertRaises(ValueError):
            fetch_catalog(VTEX, fetcher(web))

    def test_run_matches_catalog_without_per_candidate_requests(self):
        web = Web()
        web.routes["https://ct.example.co/products.json?limit=250&page=1"] = {"products": [
            {"id": 7, "title": "Termo Acero Inoxidable 500 ml", "handle": "t", "variants": [{"price": "45000.00", "available": True}]},
            {"id": 8, "title": "Silla gamer", "handle": "s", "variants": [{"price": "500000.00"}]}]}
        candidates = [{"id": f"BK-{i}", "name": "Termo acero inoxidable 500 ml", "category": None, "priority": "alta",
                       "dropi_id": None, "bakata_price_minor": None} for i in range(3)]
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(str(Path(tmp) / "m.sqlite"))
            report = run(db, candidates, [CAT], fetcher(web), {})
            self.assertEqual([c["matched"] for c in report["candidates"]], [1, 1, 1])
            # One catalogue page plus one cached JSON-LD read for the probable listing (not one per candidate).
            self.assertEqual(db.execute("SELECT query FROM searches ORDER BY rowid").fetchall(),
                             [("catalog:1",), ("jsonld:7",)])
            # Unrelated catalogue items are not stored as match decisions.
            self.assertEqual(db.execute("SELECT count(*) FROM matches WHERE external_id='8'").fetchone()[0], 0)
            markdown = render(report)
            self.assertIn("$45.000", markdown)
            self.assertIn("desconocido", markdown)          # margin/CPA/ROAS without costs
            self.assertNotIn("None", markdown)
            db.close()


class JsonLdEnrichmentTests(unittest.TestCase):
    def test_gtin_and_brand_from_product_page_but_never_price(self):
        from intelligence.market_adapters import MarketListing, enrich_from_json_ld
        listing = MarketListing("sh", "9", "Termo", "https://sh.example.co/products/t", None, None, "V", "COP",
                                4769100, None, True, None)
        page = ('<script type="application/ld+json">{"@type":"Product","name":"Termo","gtin13":"7702004003508",'
                '"brand":{"name":"Imusa"},"offers":{"@type":"Offer","price":"1","priceCurrency":"COP"}}</script>')
        f = PoliteFetcher(open=lambda u, t: Response(200, "text/html", page.encode()) if u == listing.url
                          else Response(404, "", b""), clock=lambda: 0.0, sleep=lambda s: None)
        result, enriched = enrich_from_json_ld(listing, f)
        self.assertEqual((enriched.gtin, enriched.brand, enriched.price_minor), ("07702004003508", "Imusa", 4769100))
        self.assertEqual((result.query, result.status), ("jsonld:9", "ok"))
        two = page + page.replace("Termo", "Otro")
        f = PoliteFetcher(open=lambda u, t: Response(200, "text/html", two.encode()), clock=lambda: 0.0, sleep=lambda s: None)
        self.assertIsNone(enrich_from_json_ld(listing, f)[1].gtin)   # ambiguous page: nothing taken


class EconomicsTests(unittest.TestCase):
    def test_unknown_cost_keeps_economics_unknown(self):
        out = evaluate([5000000, 6000000, 7000000], Costs())
        self.assertEqual(out["competitive_price_minor"], 6000000)
        self.assertIsNone(out["scenarios"])
        self.assertIsNone(out["min_viable_price_minor"])
        self.assertEqual(out["missing_inputs"], ["supplier_cost_minor", "shipping_minor"])

    def test_contribution_cpa_roas_and_min_viable_price(self):
        costs = Costs(2500000, 1200000, 100000, 200000, 400)
        out = evaluate([5700000], costs)
        s = out["scenarios"]["median"]
        self.assertEqual(s["contribution_minor"], 5700000 - 4000000 - 228000)
        self.assertEqual(s["max_cpa_minor"], s["contribution_minor"])
        self.assertEqual(s["breakeven_roas"], round(5700000 / s["contribution_minor"], 2))
        self.assertEqual(out["min_viable_price_minor"], 4166667)
        self.assertIsNone(evaluate([], costs)["scenarios"])

    def test_rounding_matches_shared_scoring_engine(self):
        from intelligence.market_economics import min_viable_price, unit_economics
        costs = Costs(1000001, 0, 0, 0, 333)   # variable deduction is rounded up by UnitEconomics
        s = evaluate([3000001], costs)["scenarios"]["median"]
        self.assertEqual(s["contribution_minor"], unit_economics(3000001, costs).contribution_minor)
        self.assertEqual(s["contribution_minor"], 3000001 - 1000001 - (3000001 * 333 + 9999) // 10000)
        p = min_viable_price(costs)
        self.assertGreaterEqual(unit_economics(p, costs).contribution_minor, 0)
        self.assertLess(unit_economics(p - 1, costs).contribution_minor, 0)

    def test_quantiles_and_saturation(self):
        self.assertEqual(quantiles([4, 1, 3, 2])["median"], 2)
        self.assertIsNone(quantiles([None, 0]))
        self.assertEqual(saturation(0, 0, 0), "sin_evidencia")
        self.assertEqual(saturation(1, 1, 1), "baja")
        self.assertEqual(saturation(9, 2, 1), "alta")


class AcquisitionMetricsTests(unittest.TestCase):
    def test_scope_and_exact_logical_counts_with_reused_fetcher(self):
        from intelligence.acquisition_metrics import AcquisitionMetrics
        from intelligence.market_adapters import SearchResult
        from intelligence.store_probe import Blocked
        routes = {
            "https://sh.example.co/robots.txt": Response(200, "text/plain", b"User-agent: *\nDisallow: /private"),
            "https://sh.example.co/a": Response(200, "application/json", b"[]"),
        }
        fetch = PoliteFetcher(open=lambda u,t: routes[u], clock=lambda:0.0, sleep=lambda s:None)
        fetch.get("https://sh.example.co/a")  # earlier run; robots already cached
        ticks = iter((0,10,30,40,70,100))
        metrics = AcquisitionMetrics(fetch, clock=lambda:next(ticks))
        self.assertEqual(metrics.get("https://sh.example.co/a").body, b"[]")
        with self.assertRaises(Blocked):
            metrics.get("https://sh.example.co/private")
        metrics.record_result(SearchResult("sh","a","https://sh.example.co/a","ok","fixture","a"*64,()))
        metrics.record_result(SearchResult("sh","b","https://sh.example.co/private","blocked","fixture",None,()))
        report = metrics.summary(unique_observed=0)
        total = report["total"]
        self.assertEqual((total["logical_gets"],total["budgeted_opener_attempts"],total["responses"]), (2,1,1))
        self.assertEqual((total["blocked_exceptions"],total["returned_body_bytes"],total["get_elapsed_ns"]), (1,2,50))
        self.assertEqual((total["operations"],total["ok"],total["blocked"],total["body_digest_receipts"]), (2,1,1,1))
        self.assertEqual(report["elapsed_ns"],100)
        self.assertNotIn("/private", json.dumps(report))
        self.assertFalse(report["coverage_verified"])

    def test_generic_transport_does_not_invent_opener_counts_or_costs(self):
        from intelligence.acquisition_metrics import AcquisitionMetrics
        from unittest.mock import Mock
        fetch = Mock()
        fetch.get.return_value = Response(200,"application/json",b"[]")
        metrics = AcquisitionMetrics(fetch)
        metrics.get("https://sh.example.co/a")
        fetch.get.side_effect = RuntimeError("fixture")
        with self.assertRaises(RuntimeError):
            metrics.get("https://sh.example.co/b")
        report = metrics.summary(unique_observed=0)
        self.assertEqual(report["total"]["other_exceptions"],1)
        self.assertIsNone(report["total"]["budgeted_opener_attempts"])
        self.assertIsNone(report["provider_token_usage"])
        self.assertIsNone(report["cost"])
        self.assertEqual(fetch.get.call_count,2)


class ObservationDeltaTests(unittest.TestCase):
    def test_completed_history_unknown_transitions_and_absence(self):
        from dataclasses import replace
        from intelligence.market_adapters import MarketListing, SearchResult
        from intelligence.market_store import begin_run, finish_run, record_search, observation_delta, previous_listing
        with closing(open_store(":memory:")) as db:
            base = MarketListing("sh", "1", "Termo", "https://sh.example.co/products/t", None, None,
                                 None, "COP", 100000, None, True, 5)
            def write(rows, status):
                ident = begin_run(db, ["sh"], 1)
                result = SearchResult("sh", "termo", base.url, "ok", "fixture", "a"*64, tuple(rows))
                record_search(db, ident, result)
                finish_run(db, ident, status)
                return ident
            first = write([base, replace(base, external_id="2"), replace(base, external_id="3"),
                           replace(base, external_id="4")], "completed")
            failed = write([replace(base, price_minor=900000)], "failed")
            current = write([replace(base, price_minor=120000, available=False, stock_reported=0),
                             replace(base, external_id="2", price_minor=None, stock_reported=None, brand="Marca"),
                             replace(base, external_id="3", currency="USD", price_minor=1000),
                             replace(base, external_id="5")], "completed")
            delta = observation_delta(db, current)
            self.assertEqual(delta, observation_delta(db, current))
            self.assertEqual(delta["total"], {"observed":4, "first_observed":1, "changed":3, "unchanged":0,
                "price_changed":1, "availability_changed":1, "stock_changed":1,
                "information_gained":1, "information_lost":1})
            self.assertEqual(delta["by_source"]["sh"], delta["total"])
            self.assertFalse(delta["absence_evaluated"])
            self.assertFalse(delta["coverage_verified"])
            self.assertEqual(previous_listing(db, current, "sh", "1")[0], 100000)
            self.assertEqual(observation_delta(db, first)["total"]["first_observed"], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 3)
            with self.assertRaises(ValueError):
                observation_delta(db, failed+100)

    def test_empty_run_and_same_identity_across_sources(self):
        from dataclasses import replace
        from intelligence.market_adapters import MarketListing, SearchResult
        from intelligence.market_store import begin_run, finish_run, record_search, observation_delta
        with closing(open_store(":memory:")) as db:
            row = MarketListing("sh", "1", "Termo", "https://sh.example.co/products/t", None, None,
                                None, "COP", 100000, None, None, None)
            first = begin_run(db, ["sh","vt"], 1)
            for item in (row, replace(row, source="vt", url="https://vt.example.co/1/p")):
                result = SearchResult(item.source, "termo", item.url, "ok", "fixture", "a"*64, (item,))
                record_search(db, first, result)
                record_search(db, first, result)
            finish_run(db, first, "completed")
            self.assertEqual(observation_delta(db, first)["total"]["observed"], 2)
            empty = begin_run(db, ["sh"], 1)
            self.assertEqual(observation_delta(db, empty)["total"]["observed"], 0)
            self.assertEqual(observation_delta(db, empty)["by_source"], {})


class RunTests(unittest.TestCase):
    def test_cli_reads_persistent_bridge_without_candidate_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge_path = root / "bridge.sqlite"
            now = datetime.now(timezone.utc).replace(microsecond=0)
            row = {"external_id": "17", "sku": "A-17", "title": "Lámpara de escritorio", "type": "simple",
                   "base_price": "12000", "suggested_price": "25000", "simple_stock": 12,
                   "categories": ["Iluminación"], "warehouse": "Fixture"}
            raw = json.dumps({"schema": "bakata-dropify-bridge-v1", "captured_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "store_id": "7", "page": 1, "page_size": 10, "offset": 0, "possible_next": False,
                              "approval_ref": "fixture-read", "query_sha256": "0" * 64, "rows": [row]}).encode()
            with closing(sqlite3.connect(bridge_path)) as bridge:
                with bridge:
                    BridgeArchive(bridge).ingest(raw, "fixture", now)

            seen = {}

            def fake_run(db, candidates, sources, fetcher, costs, commercial=None, dropi=None):
                seen["candidates"] = candidates
                seen["costs"] = costs
                seen["dropi"] = dropi
                return {"run_id": 1, "generated_at": now.isoformat(), "commercial_archive": None, "sources": [],
                        "blocked_sources": [], "candidates": []}

            with patch("intelligence.market_run.run", side_effect=fake_run):
                market_main(["--db", str(root / "market.sqlite"), "--dropi-bridge", str(bridge_path),
                             "--dropi-store", "7", "--limit", "1", "--out", str(root / "report.json")])

            self.assertEqual(seen["candidates"], catalog_candidates(bridge_path, "7", limit=1))
            self.assertEqual(seen["candidates"][0]["id"], "dropi-7-17")
            self.assertEqual(seen["costs"], {})  # Missing costs are not filled from Dropi's reported base price.
            self.assertEqual(seen["dropi"]["dropi-7-17"]["status"], "fresh")
            self.assertFalse((root / "candidates.json").exists())

    def test_bridge_candidates_do_not_use_legacy_csv_provenance(self):
        with self.assertRaises(SystemExit):
            market_main(["--db", "market.sqlite", "--dropi-bridge", "bridge.sqlite",
                         "--dropi-store", "7", "--commercial-db", "commercial.sqlite",
                         "--out", "report.json"])

    def test_end_to_end_two_runs_detects_price_change_and_rejects_similar(self):
        web = Web()
        q_vtex = "https://vt.example.co/api/catalog_system/pub/products/search?ft=termo%20acero%20inoxidable&_from=0&_to=9"
        q_shop = ("https://sh.example.co/search/suggest.json?q=termo%20acero%20inoxidable"
                  "&resources%5Btype%5D=product&resources%5Blimit%5D=10")
        web.routes[q_vtex] = [vtex_product("1", "Termo Acero Inoxidable 500 ml", 25600.0),
                              vtex_product("2", "Termo Acero Inoxidable 1 L", 30000.0, ean="4006381333931"),
                              vtex_product("1", "Termo Acero Inoxidable 500 ml", 25600.0)]  # identical duplicate
        web.routes[q_shop] = shop_payload({"id": 9, "title": "Termo acero inoxidable 500ml", "url": "/products/t",
                                           "price_min": "47691.00", "price_max": "47691.00", "vendor": "TECNO",
                                           "available": True})
        candidates = [{"id": "BK-1", "name": "Termo acero inoxidable 500 ml", "category": "Hogar",
                       "priority": "alta", "dropi_id": None, "bakata_price_minor": None}]
        with tempfile.TemporaryDirectory() as tmp:
            db = open_store(str(Path(tmp) / "m.sqlite"))
            first = run(db, candidates, [VTEX, SHOP], fetcher(web), {})
            c = first["candidates"][0]
            self.assertEqual(c["matched"], 2)               # 500 ml listings only
            self.assertEqual(first["observation_delta"]["total"]["first_observed"], 3)
            self.assertEqual(first["review_triage"]["counts"]["evidence-review"], 1)
            self.assertFalse(first["review_triage"]["model_dispatch_authorized"])
            self.assertEqual(first["review_triage"]["shortlist"], [])
            metrics = first["acquisition_metrics"]
            self.assertEqual(metrics["total"]["operations"], 3)
            self.assertEqual(metrics["total"]["logical_gets"], 3)
            self.assertEqual(metrics["total"]["budgeted_opener_attempts"], 5)  # two robots + three gets
            self.assertEqual(metrics["total"]["unique_observed"], 3)
            self.assertEqual(metrics["by_source"]["vt"]["listing_rows"], 2)
            self.assertEqual(metrics["model_calls"], 0)
            self.assertIsNone(metrics["cost"])
            self.assertEqual(c["rejected_similar"], 1)       # the 1 L product
            self.assertEqual(c["economics"]["market"]["min"], 2560000)
            self.assertIsNone(c["economics"]["scenarios"])
            self.assertEqual(c["competition"], "media")
            # Both copies describe the same product and must agree on the new price.
            for idx in (0, 2):
                web.routes[q_vtex][idx]["items"][0]["sellers"][0]["commertialOffer"]["Price"] = 23040.0
            second = run(db, candidates, [VTEX, SHOP], fetcher(web), {})
            self.assertIn("material-price-change", second["review_triage"]["items"][0]["signals"])
            delta = second["observation_delta"]["total"]
            self.assertEqual((delta["observed"], delta["changed"], delta["unchanged"], delta["price_changed"]), (3, 1, 2, 1))
            changed = [l for l in second["candidates"][0]["listings"] if l["price_change_pct"] is not None]
            self.assertEqual([(l["source"], l["price_change_pct"]) for l in changed], [("vt", -10.0)])
            self.assertEqual(db.execute("SELECT count(*) FROM listings WHERE run_id=1").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT status FROM runs ORDER BY id").fetchall(), [("completed",), ("completed",)])
            # 2 searches per run, plus one JSON-LD read per run for the Shopify listing without GTIN.
            self.assertEqual(db.execute("SELECT count(*) FROM searches WHERE body_sha256 IS NOT NULL").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT count(*) FROM searches WHERE query LIKE 'jsonld:%'").fetchone()[0], 2)
            db.close()

    def test_foreign_database_is_refused_and_costs_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "o.sqlite"
            sqlite3.connect(other).execute("CREATE TABLE x(a)").connection.commit()
            with self.assertRaises(ValueError):
                open_store(str(other))
            csv_path = Path(tmp) / "c.csv"
            csv_path.write_text("candidate_id,supplier_cost_cop,shipping_cop,fixed_fee_cop,return_reserve_cop,variable_fee_bps\n"
                                "BK-1,25000,,,,400\n", encoding="utf-8")
            costs = load_costs(csv_path)["BK-1"]
            self.assertEqual((costs.supplier_cost_minor, costs.shipping_minor), (2500000, None))
            self.assertEqual(costs.missing(), ["shipping_minor"])

    def test_registry_policy(self):
        self.assertTrue(all(s.kind for s in usable()))
        self.assertIn("mercadolibre", [s.source for s in SOURCES if s.status == "blocked"])
        self.assertEqual(by_name("olimpica").status, "blocked")
        self.assertNotIn("olimpica", [s.source for s in usable()])
        from unittest.mock import Mock
        transport = Mock()
        for name in ("olimpica", "mercadolibre", "homecenter"):
            with self.assertRaises(ValueError):
                search(by_name(name), "termo", transport)
            with self.assertRaises(ValueError):
                fetch_catalog(by_name(name), transport)
        self.assertEqual(transport.mock_calls, [])
        with self.assertRaises(ValueError):
            MarketSource("x", "x.co", None, "usable", "r", "d")
        with self.assertRaises(ValueError):
            MarketSource("x", "x.co", "vtex-search", "usable", "r", "d", min_interval_s=0.5)


if __name__ == "__main__":
    unittest.main()
