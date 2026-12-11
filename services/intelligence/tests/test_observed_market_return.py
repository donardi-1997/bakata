import hashlib
import hmac
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_observed_market import NOW
from test_observed_market_batch import candidate
from intelligence.observed_market_journal import ObservedMarketJournal
from intelligence.observed_market_return import sign, DOMAIN
from intelligence.market_adapters import MarketListing, SearchResult, search_url


class ReturnTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j = ObservedMarketJournal.initialize(Path(tmp.name)/"journal.sqlite", budget=6)
        self.addCleanup(self.j.close)
        self.row = candidate(324)
        self.key = b"k"*32

    def test_closed_journal_exact_projection(self):
        def respond(source, query):
            listing = MarketListing(source.source,"fixture-1","Termo acero 500 ml",
                                    "https://"+source.host+"/termo/p",None,None,None,
                                    "COP",3990000,None,True,None)
            return SearchResult(source.source,query,search_url(source,query),"ok","fixture","a"*64,(listing,))
        result = self.j.run_fixture([self.row],["easy"],now=NOW,search_budget=1,searcher=respond)
        env = sign(self.j,result["batch_id"],self.row,now=NOW,key=self.key)
        p = json.loads(env["payload"])
        self.assertEqual(env["mac"],hmac.new(self.key,DOMAIN+env["payload"].encode(),hashlib.sha256).hexdigest())
        self.assertEqual(p["binding"]["request_id"],self.row["request_id"])
        self.assertEqual(p["slots"][0]["references"][0]["price_minor"],3990000)
        self.assertEqual(p["slots"][0]["references"][0]["equivalence"],"unreviewed")
        self.assertFalse(p["persistence_authorized"])
        self.assertTrue(p["fixture_only"])
        self.assertNotIn("payload",p["binding"])
        for row,key,now in ((candidate(325),self.key,NOW),(self.row,b"x",NOW),
                            (self.row,self.key,NOW+86401)):
            with self.assertRaises(ValueError):
                sign(self.j,result["batch_id"],row,now=now,key=key)

    def test_reconciled_unknown_does_not_invent_evidence(self):
        with self.assertRaises(KeyboardInterrupt):
            self.j.run_fixture([self.row],["easy","pepeganga"],now=NOW,search_budget=2,
                               searcher=Mock(side_effect=KeyboardInterrupt()))
        batch_id, = self.j.db.execute("SELECT id FROM batches").fetchone()
        with self.assertRaises(ValueError):
            sign(self.j,batch_id,self.row,now=NOW,key=self.key)
        preview = self.j.reconciliation_preview(batch_id)
        self.j.reconcile_fixture(batch_id,expected_sha256=preview["inspected_sha256"],
                                 operator_ref="fixture",reason="interrupted",now=NOW+1)
        p = json.loads(sign(self.j,batch_id,self.row,now=NOW+1,key=self.key)["payload"])
        self.assertEqual([s["state"] for s in p["slots"]],["unconfirmed","not-attempted"])
        self.assertTrue(all(s["references"]==[] and s["returned"] is None for s in p["slots"]))
