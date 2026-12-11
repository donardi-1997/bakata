import json
import os
import tempfile
import unittest
from pathlib import Path
from intelligence.international_ad_history import History, compare
from intelligence.international_ad_signal import report
from test_international_ad_signal import fixture, ad


def packet(date="2026-12-11"):
    e=fixture()
    e["as_of"]=date
    e["product_ref"]="a"*64
    for m in e["markets"]:
        m["observed_on"]=date
    e["local_sellers"]["observed_on"]=date
    return {"schema":"bakata-trend-radar-packet-v1",
            "observation":{"identity":"a"*64,"digest":"b"*64,"observed_at":"2026-12-11T15:00:00.000Z"},
            "evidence":e,"commercial_authorized":False,"dispatch_authorized":False}


def raw(p):
    return json.dumps(p).encode()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"history.sqlite"
        History.initialize(self.path)
        self.h=History(self.path)
        self.addCleanup(self.h.close)

    def test_replay_conflict_and_timeline(self):
        first=raw(packet())
        self.assertEqual(self.h.append(first,today="2026-12-11")["state"],"stored")
        self.assertEqual(self.h.append(first,today="2026-12-11")["state"],"replay")
        changed=packet();changed["evidence"]["local_sellers"]["seller_refs"]=[]
        with self.assertRaises(ValueError): self.h.append(raw(changed),today="2026-12-11")
        second=packet("2026-12-18");second["evidence"]["markets"][0]["ads"].append(ad(8))
        second["evidence"]["markets"][2]["ads"]=[]
        second["evidence"]["local_sellers"]["seller_refs"].append("seller-2")
        self.h.append(raw(second),today="2026-12-18")
        t=self.h.timeline("a"*64,today="2026-12-18")
        self.assertEqual(len(t["revisions"]),2)
        self.assertEqual(t["latest_comparison"]["markets"]["US"]["newly_observed_active"],["ad-8"])
        self.assertEqual(t["latest_comparison"]["markets"]["CO"]["not_observed_active_again"],["ad-3"])
        self.assertFalse(t["latest_comparison"]["ad_removal_verified"])
        self.assertEqual(t["latest_comparison"]["local_sellers"]["newly_observed"],["seller-2"])
        self.assertEqual(t["latest_reassessed"]["state"],"priority-for-research")
        self.assertEqual(self.h.timeline("a"*64,today="2026-12-26")["latest_reassessed"]["state"],"needs-evidence")

    def test_noncomparable(self):
        a=packet();b=packet("2026-12-18")
        b["evidence"]["markets"][0]["query_refs"]=["different"]
        b["evidence"]["markets"][1]["status"]="partial"
        b["evidence"]["markets"][2]["ads"][0]["advertiser_group_ref"]="different"
        b["evidence"]["local_sellers"]["source_refs"]=["different","market-2"]
        r=compare(raw(a),raw(b))
        for country in ("US","ES","CO"):
            self.assertEqual(r["markets"][country]["state"],"not-comparable")
        self.assertEqual(r["local_sellers"]["state"],"not-comparable")
        b=packet("2026-12-18")
        b["evidence"]["markets"][0]["observed_on"]="2026-12-11"
        self.assertEqual(compare(raw(a),raw(b))["markets"]["US"]["state"],"not-comparable")

    def test_future_out_of_order_and_missing(self):
        with self.assertRaises(ValueError): self.h.append(raw(packet("2026-12-18")),today="2026-12-11")
        self.h.append(raw(packet("2026-12-18")),today="2026-12-18")
        with self.assertRaises(ValueError): self.h.append(raw(packet()),today="2026-12-18")
        self.assertEqual(self.h.timeline("c"*64,today="2026-12-18")["revisions"],[])

    def test_integrity_readonly_and_private(self):
        self.h.append(raw(packet()),today="2026-12-11")
        r=History(self.path,readonly=True)
        try:
            self.assertEqual(len(r.timeline("a"*64,today="2026-12-11")["revisions"]),1)
            with self.assertRaises(ValueError): r.append(raw(packet()),today="2026-12-11")
        finally:
            r.close()
        self.h.db.execute("UPDATE revisions SET sha=?",("c"*64,))
        with self.assertRaises(ValueError): self.h.timeline("a"*64,today="2026-12-11")
        with self.assertRaises(ValueError): self.h.append(raw(packet()),today="2026-12-11")
        os.chmod(self.path,0o644)
        with self.assertRaises(ValueError): History(self.path)

    def test_reopen_and_exclusive_create(self):
        self.h.append(raw(packet()),today="2026-12-11")
        with self.assertRaises(FileExistsError): History.initialize(self.path)
        r=History(self.path)
        try:
            self.assertEqual(r.timeline("a"*64,today="2026-12-11")["revisions"][0]["as_of"],"2026-12-11")
        finally:
            r.close()
