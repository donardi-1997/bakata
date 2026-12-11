import json
import unittest
from unittest.mock import Mock
from test_observed_market import packet, NOW
from intelligence.observed_market import canonical, digest
from intelligence.observed_market_batch import prepare, run
from intelligence.market_adapters import SearchResult, search_url


def candidate(external_id):
    snap = packet()
    row = json.loads(snap["payload"])
    row["external_id"] = str(external_id)
    snap["payload"] = canonical(row)
    snap["identity"] = digest(json.dumps([row["store"], row["external_id"]],
                                         ensure_ascii=True, separators=(",", ":")).replace("/", r"\/"))
    snap["observation_digest"] = digest(snap["payload"])
    snap["request_id"] = digest(canonical(["observed-research-intent-v1", snap["identity"],
                                            snap["observed_at"], snap["observation_digest"]]))
    return snap


def empty(source, query):
    return SearchResult(source.source, query, search_url(source, query), "ok", "fixture", "a"*64, ())


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.rows = [candidate(324), candidate(325)]
        self.sources = ["pepeganga", "easy"]

    def test_complete_empty_is_not_error(self):
        searcher = Mock(side_effect=empty)
        out = run(self.rows, self.sources, now=NOW, search_budget=4, searcher=searcher)
        self.assertEqual(out["state"], "complete")
        self.assertEqual(out["charged_searches"], 4)
        self.assertEqual(out["not_attempted_searches"], 0)
        self.assertEqual(searcher.call_count, 4)
        for item, snap in zip(out["results"], self.rows):
            self.assertEqual(item["request_id"], snap["request_id"])
            self.assertEqual(item["observation_digest"], snap["observation_digest"])
            self.assertEqual(item["state"], "complete")
            self.assertNotIn("payload", item)
            for slot in item["sources"]:
                self.assertEqual(slot["receipt"]["returned"], 0)
                self.assertEqual(slot["state"], "ok")
        for flag in ("transport_verified", "coverage_verified", "persistence_authorized",
                     "dispatch_authorized", "commercial_authorized", "spend_authorized"):
            self.assertIs(out[flag], False)

    def test_prevalidate_everything_before_search(self):
        searcher = Mock()
        bad = dict(self.rows[1], request_id="0"*64)
        for rows, sources, budget, now in (
            ([self.rows[0], bad], self.sources, 4, NOW),
            ([self.rows[0]]*2, self.sources, 4, NOW),
            (self.rows, self.sources, 3, NOW),
            (self.rows, self.sources, 61, NOW),
            (self.rows, self.sources, True, NOW),
            (self.rows, ["olimpica"], 2, NOW),
            (self.rows, ["homecenter"], 2, NOW),
            (self.rows, ["hogarizado"], 2, NOW),
            (self.rows, ["missing-source"], 2, NOW),
            (self.rows, ["easy", "easy"], 4, NOW),
            (self.rows, self.sources, 4, NOW+86401),
            ([candidate(i) for i in range(1,22)], ["easy"], 21, NOW),
        ):
            with self.subTest(sources=sources, budget=budget), self.assertRaises(ValueError):
                run(rows, sources, now=now, search_budget=budget, searcher=searcher)
        searcher.assert_not_called()

    def test_stop_on_non_ok_preserve_prior_receipt(self):
        for status in ("blocked", "http_error", "unparseable"):
            def second(source, query):
                if source.source == "easy":
                    return SearchResult(source.source, query, search_url(source, query),
                                        status, "fixture", None, ())
                return empty(source, query)
            searcher = Mock(side_effect=second)
            out = run(self.rows, self.sources, now=NOW, search_budget=4, searcher=searcher)
            self.assertEqual(out["state"], "stopped")
            self.assertEqual(out["charged_searches"], 2)
            self.assertEqual(out["not_attempted_searches"], 2)
            self.assertEqual(searcher.call_count, 2)
            self.assertEqual([s["state"] for s in out["results"][0]["sources"]], ["ok", status])
            self.assertEqual(out["results"][1]["state"], "not-attempted")
            self.assertIsNone(out["results"][1]["sources"][0]["receipt"])

    def test_unconfirmed_and_malformed_do_not_retry(self):
        for effect in (TimeoutError("private content"), lambda s,q: {"bad": "raw"}):
            searcher = Mock(side_effect=effect)
            out = run(self.rows, self.sources, now=NOW, search_budget=4, searcher=searcher)
            self.assertEqual(out["charged_searches"], 1)
            self.assertEqual(out["not_attempted_searches"], 3)
            self.assertEqual(out["results"][0]["sources"][0]["state"], "unconfirmed")
            self.assertEqual(searcher.call_count, 1)
            self.assertNotIn("private content", json.dumps(out))
            self.assertNotIn('"raw"', json.dumps(out))

    def test_plan_is_only_advisory(self):
        plan = prepare(self.rows, self.sources, now=NOW, search_budget=4)
        self.assertEqual(plan["planned_searches"], 4)
        self.assertIs(plan["dispatch_authorized"], False)
        self.assertIs(plan["spend_authorized"], False)
