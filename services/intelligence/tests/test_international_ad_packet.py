import json
import unittest
from intelligence.international_ad_packet import evaluate, MAX_INPUT


def packet():
    return {"schema":"bakata-trend-radar-packet-v1",
            "observation":{"identity":"a"*64,"digest":"b"*64,"observed_at":"2026-12-11T15:00:00.000Z"},
            "evidence":{"product_ref":"a"*64,"as_of":"2026-12-11","markets":[],"local_sellers":None},
            "commercial_authorized":False,"dispatch_authorized":False}


class PacketTests(unittest.TestCase):
    def test_unknown_and_binding(self):
        p=packet(); r=evaluate(json.dumps(p).encode())
        self.assertEqual(r["result"]["state"],"needs-evidence")
        self.assertEqual(r["observation"],p["observation"])
        self.assertFalse(r["live_observation_verified"])
        self.assertFalse(r["evidence_authenticated"])

    def test_invalid(self):
        for key in ("dispatch_authorized","commercial_authorized"):
            p=packet();p[key]=True
            with self.assertRaises(ValueError): evaluate(json.dumps(p).encode())
        p=packet();p["evidence"]["product_ref"]="c"*64
        with self.assertRaises(ValueError): evaluate(json.dumps(p).encode())
        p=packet();p["observation"]["observed_at"]="2026-12-12T00:00:00.000Z"
        with self.assertRaises(ValueError): evaluate(json.dumps(p).encode())
        with self.assertRaises(ValueError): evaluate(b'{"x":1,"x":2}')
        with self.assertRaises(ValueError): evaluate(b"x"*(MAX_INPUT+1))
