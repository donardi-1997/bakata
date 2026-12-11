import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_observed_market import NOW
from test_observed_market_batch import candidate, empty
from intelligence.observed_market import digest
from intelligence.observed_market_journal import ObservedMarketJournal
from intelligence.observed_market_consumer import collect_fixture, deliver_fixture


class ConsumerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j=ObservedMarketJournal.initialize(Path(tmp.name)/"journal.sqlite",budget=6)
        self.addCleanup(self.j.close)
        self.rows=[candidate(324),candidate(325)]
        self.key=b"k"*32
        self.search=Mock(side_effect=empty)
        self.saved={}
        self.read=Mock(side_effect=self.saved.get)
        self.write=Mock(side_effect=self.receive)

    def receive(self, env):
        p=json.loads(env["payload"])
        ev={"schema":"bakata-fixture-market-return-verification-v1",
            **{k:p[k] for k in ("batch_id","closed_at","binding","slots","fixture_only",
                "persistence_authorized","commercial_authorized","dispatch_authorized","spend_authorized")}}
        self.saved[p["binding"]["request_id"]]={"schema":"bakata-fixture-market-receipt-v1",
            "state":"current-fixture","accepted_at":NOW,"payload_sha256":"b"*64,
            "first_envelope_payload_sha256":digest(env["payload"]),"evidence":ev,
            "fixture_only":True,"persistence_authorized":False,"commercial_authorized":False,
            "dispatch_authorized":False,"spend_authorized":False}
        return "saved"

    def collect(self):
        return collect_fixture(self.j,self.rows,["easy"],now=NOW,search_budget=2,searcher=self.search)

    def deliver(self,batch,rows=None):
        return deliver_fixture(self.j,batch,self.rows if rows is None else rows,
                               now=NOW,key=self.key,inspect=self.read,accept=self.write)

    def test_two_phases_and_exact_replay(self):
        batch=self.collect()["batch_id"]
        self.write.assert_not_called()
        self.assertEqual(self.search.call_count,2)
        self.assertEqual(self.collect()["batch_id"],batch)
        self.assertEqual(self.search.call_count,2)
        first=self.deliver(batch)
        self.assertEqual(first["delivery_state"],"complete")
        self.assertEqual([r["state"] for r in first["results"]],["received","received"])
        self.assertEqual(self.write.call_count,2)
        self.assertFalse(first["commercial_authorized"])
        second=self.deliver(batch)
        self.assertEqual([r["state"] for r in second["results"]],["already-received"]*2)
        self.assertEqual(self.write.call_count,2)
        self.assertEqual(self.search.call_count,2)

    def test_all_bindings_validated_before_receiving(self):
        batch=self.collect()["batch_id"]
        for rows in (self.rows[:1],self.rows[::-1],[self.rows[0],candidate(326)]):
            with self.assertRaises(ValueError):
                self.deliver(batch,rows)
        self.read.assert_not_called()
        self.write.assert_not_called()

    def test_lost_ack_requires_explicit_recovery(self):
        batch=self.collect()["batch_id"]
        def lost(env):
            self.receive(env)
            raise TimeoutError("private receiver diagnostic")
        self.write.side_effect=lost
        report=self.deliver(batch)
        self.assertEqual([r["state"] for r in report["results"]],["write-unconfirmed","not-attempted"])
        self.assertNotIn("private receiver",json.dumps(report))
        self.assertEqual(self.write.call_count,1)
        self.write.side_effect=self.receive
        again=self.deliver(batch)
        self.assertEqual([r["state"] for r in again["results"]],["already-received","received"])
        self.assertEqual(self.write.call_count,2)
        self.assertEqual(self.search.call_count,2)

    def test_conflict_and_read_failure_stop_before_writes(self):
        batch=self.collect()["batch_id"]
        self.read.side_effect=TimeoutError("private")
        self.assertEqual(self.deliver(batch)["results"][0]["state"],"read-unconfirmed")
        self.write.assert_not_called()
        self.read.side_effect=lambda _: {"state":"historical-fixture"}
        self.assertEqual(self.deliver(batch)["results"][0]["state"],"receipt-conflict")
        self.write.assert_not_called()

    def test_ack_without_readback_is_not_success(self):
        batch=self.collect()["batch_id"]
        self.write.side_effect=None
        self.write.return_value="saved"
        self.assertEqual([r["state"] for r in self.deliver(batch)["results"]],
                         ["write-unconfirmed","not-attempted"])
        self.assertEqual(self.write.call_count,1)

    def test_interrupted_collection_not_delivered(self):
        self.search.side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.collect()
        batch,=self.j.db.execute("SELECT id FROM batches").fetchone()
        with self.assertRaises(ValueError):
            self.deliver(batch)
        self.read.assert_not_called()
        self.write.assert_not_called()
