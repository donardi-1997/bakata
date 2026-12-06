import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_orchestrator import _allocate
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_view import project, publish
from test_research_local_census import NOW


def fixture(ledger):
    digest = hashlib.sha256(b"fixture").hexdigest()
    row = Candidate("synthetic:dropify:7:1", "1", "Botella fixture", "", "simple",
                    ("Hogar",), "", None, None, 10, NOW, NOW, "fixture-a",
                    digest, digest, ("currency-unverified", "acquisition-cost-unknown"))
    plan = _allocate(now=NOW, policy=FilterPolicy(), page_size=1, max_pages=1,
                     history_head=("fixture-a", digest, NOW), pages=((row,),), truncated=False)
    run = ledger.register(plan, now=NOW)
    return run


class BifViewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = FunnelLedger.initialize(self.root / "ledger.sqlite")
        self.addCleanup(self.ledger.close)
        self.run = fixture(self.ledger)
        self.view = self.root / "view"
        self.view.mkdir(mode=0o750)

    def complete(self):
        lease = self.ledger.claim(self.run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.step(lease, now=NOW)

    def test_terminal_gate_and_projection(self):
        with self.assertRaises(ValueError):
            project(self.ledger, self.run, now=NOW)
        self.complete()
        result = project(self.ledger, self.run, now=NOW)
        screening = result["rows"][0]["screening"]
        self.assertEqual(result["schema"], "bakata-bif-view-v2")
        self.assertEqual(result["counts"]["shortlisted"], 1)
        self.assertEqual(result["rows"][0]["title"], "Botella fixture")
        self.assertEqual(result["rows"][0]["research_rank"], 1)
        self.assertEqual(result["rows"][0]["selection_reasons"], ["research-budget-selected"])
        self.assertEqual(result["rows"][0]["source_digest"], hashlib.sha256(b"fixture").hexdigest())
        self.assertEqual(result["rows"][0]["page_sha256"], hashlib.sha256(b"fixture").hexdigest())
        self.assertEqual(result["rows"][0]["quality_flags"],
                         ["currency-unverified", "acquisition-cost-unknown"])
        self.assertIsNone(result["rows"][0]["market_fixture_digest"])
        self.assertIsNone(result["rows"][0]["cost_digest"])
        self.assertIsNone(result["rows"][0]["price_minor"])
        self.assertEqual(screening["status"], "insufficient-evidence")
        self.assertEqual(screening["rubric_version"], "int06-v1")
        self.assertIsNone(screening["score_bps"])
        self.assertFalse(screening["eligible_for_test"])
        self.assertEqual(screening["product_ref"], result["rows"][0]["product_ref"])
        self.assertNotIn("candidate_id", screening)
        self.assertFalse(result["commercial_authorized"])
        self.assertNotIn("candidate_id", result["rows"][0])

    def test_atomic_publication_and_stale(self):
        self.complete()
        result = publish(self.ledger, self.run, self.view, now=NOW)
        path = self.view / "funnel.json"
        self.assertEqual(json.loads(path.read_text()), result)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            publish(self.ledger, self.run, self.view, now=NOW+86401)
        self.assertEqual(path.read_bytes(), before)

    def test_legacy_projection_upgrades_without_rollback(self):
        self.complete()
        legacy = project(self.ledger, self.run, now=NOW)
        legacy["schema"] = "bakata-bif-view-v1"
        legacy["rows"][0].pop("screening")
        path = self.view / "funnel.json"
        path.write_text(json.dumps(legacy, separators=(",", ":")))
        path.chmod(0o640)
        upgraded = publish(self.ledger, self.run, self.view, now=NOW)
        self.assertEqual(upgraded["schema"], "bakata-bif-view-v2")
        self.assertEqual(json.loads(path.read_text())["schema"], "bakata-bif-view-v2")

    def test_unsafe_view_directory(self):
        self.complete()
        self.view.chmod(0o777)
        with self.assertRaises(ValueError):
            publish(self.ledger, self.run, self.view, now=NOW)


if __name__ == "__main__":
    unittest.main()
