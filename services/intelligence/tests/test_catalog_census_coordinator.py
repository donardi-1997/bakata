from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.catalog_census_coordinator import initialize, adopt_pilot, status, tick
from intelligence.research_live_pilot import run
import test_research_live_pilot as fixtures


class CheckpointTests(unittest.TestCase):
    setUp = fixtures.LivePilotTests.setUp
    raw = fixtures.LivePilotTests.raw
    sleep = fixtures.LivePilotTests.sleep

    def test_adopts_only_existing_evidence_without_provider_calls(self):
        # Dedicated production-store fixture for the coordinator, never a live call.
        from intelligence.dropify_capture import policy
        from intelligence.research_live_pilot import PilotLedger
        from intelligence.dropify_bridge import BridgeArchive
        archive_path=self.root/"bridge.sqlite"
        with closing(sqlite3.connect(archive_path)) as db:
            archive=BridgeArchive(db)
            with closing(PilotLedger.initialize(self.root/"real-shape.sqlite",
                    policy("pilot-seed","1",1,3,self.now+600,"ci","a"*64),now=self.now)) as seed:
                run(seed,archive,lambda scope,timeout:self.raw(scope),
                    clock=lambda:self.now,sleep=self.sleep)
        archive_path.chmod(0o600)
        root=self.root/"checkpoint"
        root.mkdir(mode=0o700)
        initialize(root,name="catalog-ci",archive=archive_path,now=self.now)
        before=(self.root/"real-shape.sqlite").read_bytes()
        result=adopt_pilot(root,self.root/"real-shape.sqlite",now=self.now)
        self.assertEqual((result["unique_products"],result["pages_completed"],result["next_page"]),(30,3,4))
        self.assertEqual((result["requests_observed"],result["requests_new"]),(3,0))
        self.assertEqual(before,(self.root/"real-shape.sqlite").read_bytes())
        self.assertFalse(result["coverage_verified"])
        self.assertEqual(tick(root,policy_path=root/"absent.json",now=self.now)["tick_state"],
                         "awaiting-recurring-policy")
        with self.assertRaises(ValueError):
            adopt_pilot(root,self.root/"real-shape.sqlite",now=self.now)
        (root/"window-0001"/"page-001.json").write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            status(root,now=self.now)


if __name__=="__main__":
    unittest.main()
