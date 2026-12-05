import unittest
from bth_report import PHASES
from bth_compare import compare

def fixture(mode, wall):
    return {"mode":mode,"wall_seconds":wall,"sha":"a"*40,"complete":True,"missing":[],
            "phases":[{"phase":p,"status":"success","seconds":1} for p in PHASES]}

class CompareTest(unittest.TestCase):
    def test_wall_not_phase_sum(self):
        self.assertEqual(compare(fixture("sequential",199),fixture("parallel",118))["saved_seconds"],81)
    def test_reject_different_sha_or_failed(self):
        a,b=fixture("sequential",199),fixture("parallel",118)
        b["sha"]="b"*40
        with self.assertRaises(ValueError): compare(a,b)
        b["sha"]=a["sha"]
        b["phases"][0]["status"]="failure"
        with self.assertRaises(ValueError): compare(a,b)
    def test_no_saving_is_reported(self):
        self.assertLess(compare(fixture("sequential",100),fixture("parallel",110))["saved_seconds"],0)

    def test_comparison_records_order_and_sha(self):
        a,b=fixture("sequential",199),fixture("parallel",118)
        result=compare(a,b,"parallel-first")
        self.assertEqual(result["order"],"parallel-first")
        self.assertEqual(result["sha"],a["sha"])
        with self.assertRaises(ValueError): compare(a,b,"unknown")
