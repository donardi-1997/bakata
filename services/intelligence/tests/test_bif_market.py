from dataclasses import replace
import hashlib
import unittest

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy, screen
from intelligence.bif_market import FixtureListing, FixtureSearch, research
from unittest.mock import patch


class BifMarketTests(unittest.TestCase):
    def setUp(self):
        digest = hashlib.sha256(b"fixture").hexdigest()
        self.page = tuple(Candidate(
            "synthetic:dropify:7:" + str(i), str(i), "Botella acero 500 ml",
            "", "simple", ("Hogar",), "", None, None, stock,
            100, 100, "fixture", digest, digest,
            ("currency-unverified", "acquisition-cost-unknown"))
            for i, stock in ((1, 10), (2, 1), (3, 10)))
        with patch("intelligence.bif_filter.candidates", return_value=self.page):
            self.filtered = screen(None, now=100, policy=FilterPolicy())
        self.ident = self.page[0].candidate_id

    def test_probable_only_and_unknowns(self):
        fixture = FixtureSearch(self.ident, "ok", (
            FixtureListing("fixture:a", "Botella acero 500 ml", "COP", 900000, True),
            FixtureListing("fixture:b", "Botella acero 2 l", "COP", 100000, True),
            FixtureListing("fixture:c", "Botella acero 500 ml", None, 100000, True),
            FixtureListing("fixture:d", "Botella acero 500 ml", "COP", 100000, None)))
        r = research(self.filtered, self.page, (fixture,))
        first = r["results"][0]
        self.assertEqual(first["exploratory_price_minor"]["n"], 1)
        self.assertEqual(first["exploratory_price_minor"]["median"], 900000)
        self.assertEqual(first["matches"][1]["state"], "rejected")
        self.assertEqual(first["confirmed_equivalences"], 0)
        self.assertIsNone(first["acquisition_cost_minor"])
        self.assertIsNone(first["demand"])
        self.assertEqual(r["results"][1]["status"], "missing")
        self.assertFalse(r["commercial_authorized"])
        self.assertFalse(r["coverage_verified"])
        self.assertEqual(r["provider_queries"], 0)
        self.assertEqual(r, research(self.filtered, self.page, (fixture,)))

    def test_failures_are_distinct(self):
        for status in ("ok", "blocked", "error"):
            r = research(self.filtered, self.page, (FixtureSearch(self.ident, status),))
            self.assertEqual(r["results"][0]["status"], "empty" if status == "ok" else status)
            self.assertIsNone(r["results"][0]["exploratory_price_minor"])

    def test_page_and_scope(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            research(self.filtered, (replace(self.page[0], title="Changed"), *self.page[1:]), ())
        with self.assertRaises(ValueError):
            research(self.filtered, self.page, (FixtureSearch(self.page[1].candidate_id, "ok"),))
        item = FixtureSearch(self.ident, "ok")
        with self.assertRaises(ValueError):
            research(self.filtered, self.page, (item, item))
        with self.assertRaises(ValueError):
            research(replace(self.filtered, shortlist=(self.ident, self.ident)), self.page, ())

    def test_fixture_validation(self):
        for args in (("real", "Title"), ("fixture:a", "Title", "USD"),
                     ("fixture:a", "Title", "COP", True),
                     ("fixture:a", "Title", "COP", 1, 1)):
            with self.assertRaises(ValueError):
                FixtureListing(*args)
        item = FixtureListing("fixture:a", "Title")
        with self.assertRaises(ValueError):
            FixtureSearch(self.ident, "blocked", (item,))
        with self.assertRaises(ValueError):
            FixtureSearch(self.ident, "ok", (item, item))

    def test_empty_page(self):
        with patch("intelligence.bif_filter.candidates", return_value=()):
            result = screen(None, now=100)
        self.assertEqual(research(result, (), ())["results"], [])


if __name__ == "__main__":
    unittest.main()
