from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_census import LocalCensus
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_uncertainty import inspect_uncertainty
from test_research_local_census import NOW,raw


class UncertaintyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"census.sqlite"
        self.r=LocalReceipts.initialize(self.path)
        self.addCleanup(self.r.close)
        self.c=LocalCensus(self.r,"fixture-review")
        self.c.initialize(max_page=2)

    def plan(self):
        return self.c.start_window(last=1,until=NOW+60,now=NOW,operator="ci",source_ref="fixture-review")

    def review(self,now=NOW): return inspect_uncertainty(self.c,now=now)

    def test_unreserved_missing_and_expired(self):
        self.assertEqual(self.review()["disposition"],"no-active-window")
        p=self.plan()
        self.assertEqual(self.review()["disposition"],"unreserved-window-review")
        receipt=self.c.reserve(1,now=NOW)
        before=self.r.db.execute("SELECT * FROM ledger ORDER BY pk,sk").fetchall()
        result=self.review(p["until"]+1)
        self.assertEqual(result["disposition"],"blocked-no-evidence")
        self.assertTrue(result["authorization_expired"])
        self.assertFalse(result["automatic_retry"])
        self.assertFalse(result["import_allowed"])
        with self.assertRaises(ValueError):
            self.c.recover(1,receipt["attempt"],now=p["until"]+1)
        self.assertEqual(self.r.db.execute("SELECT * FROM ledger ORDER BY pk,sk").fetchall(),before)

    def test_saved_evidence_review_and_checkpoint(self):
        p=self.plan()
        a=self.c.reserve(1,now=NOW)["attempt"]
        with patch.object(self.r,"_finish",side_effect=OSError("lost")):
            with self.assertRaises(OSError): self.c.persist(1,a,raw(p,1,NOW,count=3),now=NOW)
        review=self.review(NOW+61)
        self.assertEqual(review["disposition"],"saved-evidence-review")
        self.assertTrue(review["evidence_verified"])
        result=self.c.recover(1,a,now=NOW+61)
        self.assertEqual(review["evidence_sha256"],result["sha256"])
        self.assertEqual(review["evidence_version"],result["version_id"])
        self.assertEqual(self.review(NOW+61)["disposition"],"checkpoint-review")
        self.c.close_window(now=NOW+61)
        self.assertTrue(self.review(NOW+61)["import_allowed"])

    def test_invalid_evidence_is_not_reported_recoverable(self):
        p=self.plan()
        a=self.c.reserve(1,now=NOW)["attempt"]
        with patch.object(self.r,"_finish",side_effect=OSError):
            with self.assertRaises(OSError): self.c.persist(1,a,raw(p,1,NOW),now=NOW)
        with patch.object(self.r,"_read_evidence",side_effect=ValueError("digest mismatch")):
            with self.assertRaisesRegex(ValueError,"digest mismatch"): self.review()

if __name__=="__main__": unittest.main()
