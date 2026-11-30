import unittest
from intelligence.operational_center import export, encode
from test_product_lifecycle import LifecycleTests


class OperationalCenterTests(unittest.TestCase):
    def setUp(self):
        case=LifecycleTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case=case
        self.ledger=case.ledger
        self.config=case.config

    def test_review_projection(self):
        self.case.enroll()
        self.case.approve()
        d=export(self.ledger,self.config)
        r=d["rows"][0]
        self.assertEqual(r["state"],"test-review-ready")
        self.assertTrue(r["approval_current"])
        self.assertEqual(d["budget"]["available_spend_minor"],"60000000")
        self.assertEqual(d["revision"],3)
        self.assertFalse(d["execution_authorized"])
        self.assertNotIn("events",d)
        self.assertNotIn("reviewer_ref",r)
        self.assertNotIn("config",d)
        self.assertEqual(encode(d),encode(export(self.ledger,self.config)))

    def test_legacy_pending_and_budget(self):
        self.case.register(1)
        self.case.enroll(2)
        d=export(self.ledger,self.config)
        r=d["rows"][0]
        self.assertEqual(r["state"],"testing")
        self.assertEqual(r["submitted"],1)
        self.assertEqual(r["experiments"][0]["outcome"],"pending")
        self.assertFalse(r["experiments"][0]["linked"])
        self.assertEqual(r["experiments"][0]["reservation"]["reserved_spend_minor"],"16000000")
        self.assertEqual(d["budget"]["reserved_spend_minor"],"16000000")
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_no_silent_omission(self):
        self.ledger.enroll_product(1,actor_ref="reviewer",product_ref="other",decision_ref="other",discovery_ref="catalog")
        with self.assertRaisesRegex(ValueError,"omits enrolled"):
            export(self.ledger,self.config)

    def test_not_due(self):
        self.config["first_due"]="2026-11-30"
        with self.assertRaisesRegex(ValueError,"not due"):
            export(self.ledger,self.config)

    def test_capacity(self):
        with self.assertRaisesRegex(ValueError,"exceeds"):
            encode({"oversized":"x"*262144})

if __name__=="__main__":
    unittest.main()
