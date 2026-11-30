import copy
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

import test_marketing_evaluation as fixture
from intelligence.marketing_publish import publish


class MarketingPublishTests(unittest.TestCase):
    setUp=fixture.MarketingEvaluationTests.setUp
    settle=fixture.MarketingEvaluationTests.settle
    policy=fixture.MarketingEvaluationTests.policy

    def test_atomic_private_publication_and_failed_refresh(self):
        a=self.settle()
        config=dict(metrics_batch=self.metrics,attribution=a,policy=self.policy())
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            p=directory/"marketing.json"
            self.assertEqual(publish(self.ledger,config,directory)["status"],"published")
            self.assertEqual(stat.S_IMODE(p.stat().st_mode),0o640)
            raw=p.read_bytes()
            self.assertEqual(json.loads(raw)["experiment_ref"],"exp-1")
            bad=copy.deepcopy(config);bad["attribution"]["ledger_revision"]=0
            with self.assertRaises(ValueError): publish(self.ledger,bad,directory)
            self.assertEqual(p.read_bytes(),raw)
            self.assertEqual(sorted(x.name for x in directory.iterdir()),[".publish.lock","marketing.json"])

    def test_reject_scope_change(self):
        a=self.settle()
        config=dict(metrics_batch=self.metrics,attribution=a,policy=self.policy())
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp);p=directory/"marketing.json"
            publish(self.ledger,config,directory)
            old=json.loads(p.read_bytes());old["experiment_ref"]="other"
            p.write_text(json.dumps(old));raw=p.read_bytes()
            with self.assertRaises(ValueError): publish(self.ledger,config,directory)
            self.assertEqual(p.read_bytes(),raw)
