import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from intelligence.market_publish import MAX_LISTINGS, NAME, encode, project, publish


def report(run_id=1, generated="2026-12-01T05:00:00+00:00", listings=8):
    rows = [{"state": "probable", "score": 0.9, "source": "s", "title": f"T{i}", "url": f"https://s.example.co/{i}",
             "seller": None, "brand": None, "gtin": None, "price_minor": 1000 * (i + 1), "list_price_minor": None,
             "available": True, "stock_reported": None, "price_change_pct": -10.0 if i == 0 else None,
             "availability_changed": False} for i in range(listings)]
    return {"run_id": run_id, "generated_at": generated, "sources": ["s"],
            "blocked_sources": [{"source": "mercadolibre", "status": "blocked", "reason": "robots"}],
            "candidates": [{"id": "BK-1", "name": "Termo", "query": "termo", "searches": {}, "matched": listings,
                            "confirmed": 0, "rejected_similar": 2, "sources_with_match": 1, "competition": "alta",
                            "economics": {"market": {"n": listings, "min": 1000, "p25": 2000, "median": 4500, "p75": 6000,
                                                     "max": 8000}, "missing_inputs": ["supplier_cost_minor", "shipping_minor"],
                                          "min_viable_price_minor": None, "competitive_price_minor": 4500, "scenarios": None},
                            "listings": rows}]}


class MarketPublishTests(unittest.TestCase):
    def test_projection_is_minimized_and_keeps_unknowns(self):
        p = project(report())
        c = p["candidates"][0]
        self.assertEqual(len(c["listings"]), MAX_LISTINGS)
        self.assertEqual(c["listings"][0]["price_change_pct"], "-10.0")
        self.assertIsNone(c["margin_pct"])
        self.assertEqual(c["status"], "needs_costs")
        self.assertIsNone(c["dropi_capture_at"])
        self.assertIsNone(c["dropi_capture_sha256"])
        self.assertNotIn("query", c)
        self.assertFalse(p["approval_granted"])
        json.loads(encode(p))

    def test_optional_acquisition_minimization_and_legacy_default(self):
        source = report()
        source["acquisition_metrics"] = {"schema":"bakata-market-acquisition-metrics-v1",
            "scope":"structured-market-run-and-jsonld-enrichment","coverage_verified":False,
            "model_calls":0,"elapsed_ns":1500000000,
            "total":{"operations":3,"ok":2,"blocked":1,"http_error":0,"unparseable":0,
                     "other":0,"unique_observed":2,"logical_gets":3,"budgeted_opener_attempts":None},
            "by_host":{"private.example":{"secret":"do not publish"}}}
        source["observation_delta"] = {"schema":"bakata-market-observation-delta-v1","run_id":1,
            "coverage_verified":False,"absence_evaluated":False,
            "total":{"observed":2,"first_observed":1,"changed":0,"unchanged":1}}
        self.assertNotIn("acquisition", project(source))
        self.assertNotIn("acquisition", project(report(), include_acquisition=True))
        projection = project(source, include_acquisition=True)
        a = projection["acquisition"]
        self.assertEqual(a["elapsed_ms"],1500)
        self.assertEqual(a["model_calls"],0)
        self.assertIsNone(a["budgeted_opener_attempts"])
        self.assertNotIn("private.example",encode(projection).decode())
        self.assertFalse(projection["approval_granted"])
        source["observation_delta"]["total"]["unchanged"] = 2
        with self.assertRaises(ValueError):
            project(source,include_acquisition=True)
        source["observation_delta"]["total"]["unchanged"] = 1
        source["acquisition_metrics"]["model_calls"] = True
        with self.assertRaises(ValueError):
            project(source,include_acquisition=True)

    def test_projection_keeps_dropi_capture_provenance(self):
        source = report()
        candidate = source["candidates"][0]
        candidate.update({
            "supplier_captured_at": "2026-12-01T05:00:00+00:00",
            "supplier_page_sha256": "a" * 64,
            "supplier_approval_ref": "owner-read-100",
            "supplier_sku": "SKU-17",
            "supplier_type": "simple",
            "supplier_stock_reported": 0,
            "dropi": {"status": "fresh", "captured_at": "2026-12-01T05:00:00+00:00",
                      "base_price_minor": 1200000, "simple_stock": 0, "sku": "SKU-17"},
        })
        c = project(source)["candidates"][0]
        self.assertEqual(c["dropi_capture_at"], "2026-12-01T05:00:00+00:00")
        self.assertEqual(c["dropi_capture_sha256"], "a" * 64)
        self.assertEqual(c["dropi_approval_ref"], "owner-read-100")
        self.assertEqual(c["dropi_stock_reported"], 0)
        self.assertEqual(c["dropi_stock"], 0)

    def test_projection_preserves_shared_reference_boundaries(self):
        source = report()
        for length in (64, 70, 128):
            with self.subTest(length=length):
                approval = "r" * length
                source["candidates"][0]["supplier_approval_ref"] = approval
                self.assertEqual(json.loads(encode(project(source)))["candidates"][0]["dropi_approval_ref"], approval)
        for invalid in ("", "r"*129, "r/r", "r r", "r\n", "é", True):
            with self.subTest(invalid=invalid):
                source["candidates"][0]["supplier_approval_ref"] = invalid
                with self.assertRaises(ValueError):
                    project(source)

    def test_atomic_private_publish_idempotent_and_no_rollback(self):
        with tempfile.TemporaryDirectory() as parent:
            directory = Path(parent) / "view"
            directory.mkdir(mode=0o750)
            self.assertEqual(publish(project(report(2)), directory)["status"], "published")
            self.assertEqual(stat.S_IMODE((directory / NAME).stat().st_mode), 0o640)
            self.assertEqual(publish(project(report(2)), directory)["status"], "unchanged")
            before = (directory / NAME).read_bytes()
            with self.assertRaisesRegex(ValueError, "roll back"):
                publish(project(report(1, "2026-11-24T05:00:00+00:00")), directory)
            self.assertEqual((directory / NAME).read_bytes(), before)
            os.link(directory / NAME, Path(parent) / "hard")
            with self.assertRaisesRegex(ValueError, "Unsafe market projection"):
                publish(project(report(3, "2026-12-08T05:00:00+00:00")), directory)
            directory.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "Unsafe market publication directory"):
                publish(project(report(3, "2026-12-08T05:00:00+00:00")), directory)
            directory.chmod(0o750)

    def test_size_budget(self):
        big = report()
        big["candidates"] = big["candidates"] * 60
        for c in big["candidates"]:
            c["listings"] = [dict(l, title="x" * 300) for l in c["listings"]]
        encode(project(big))  # 60 candidates x 5 listings must fit within the contract budget


if __name__ == "__main__":
    unittest.main()
