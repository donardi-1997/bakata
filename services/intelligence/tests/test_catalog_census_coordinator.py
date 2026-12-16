from contextlib import closing
from pathlib import Path
import sqlite3
import json
import stat
from unittest.mock import patch
import tempfile
import unittest

from intelligence.catalog_census_coordinator import (
    initialize, adopt_pilot, pristine_source_ref, status, tick, verify_empty_bridge,
)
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


    def traversal_fixture(self):
        from intelligence.dropify_capture import policy
        from intelligence.research_live_pilot import PilotLedger
        from intelligence.dropify_bridge import BridgeArchive
        from intelligence.catalog_census_coordinator import materialize_window
        archive_path = self.root/"historical-bridge.sqlite"
        windows = [self.root/f"historical-{n}" for n in range(1, 4)]
        for w in windows:
            w.mkdir(mode=0o700)
        with closing(sqlite3.connect(archive_path)) as db:
            archive = BridgeArchive(db)
            with closing(PilotLedger.initialize(self.root/"seed-1.sqlite",
                    policy("pilot-seed-1","1",1,3,self.now+600,"ci","a"*64),now=self.now)) as first:
                run(first,archive,lambda scope,timeout:self.raw(scope),
                    clock=lambda:self.now,sleep=self.sleep)
                materialize_window(windows[0], first)
                with closing(PilotLedger.initialize(self.root/"seed-2.sqlite",
                        policy("pilot-seed-2","1",4,13,self.now+600,"ci","a"*64),
                        now=self.now,predecessor=first)) as partial:
                    self.now += 10
                    scope = partial.start_page(now=self.now)
                    partial.save(scope,self.raw(scope),now=self.now)
                    partial.archive_saved(archive,now=self.now)
                    partial.seal_window()
                    materialize_window(windows[1], partial)
                    with closing(PilotLedger.initialize(self.root/"seed-3.sqlite",
                            policy("pilot-seed-3","1",5,13,self.now+600,"ci","a"*64),
                            now=self.now,predecessor=partial)) as final:
                        run(final,archive,lambda scope,timeout:self.raw(scope),
                            clock=lambda:self.now,sleep=self.sleep)
                        materialize_window(windows[2], final)
        archive_path.chmod(0o600)
        final_path = self.root/"seed-3.sqlite"
        final_path.chmod(0o640)
        checkpoint = self.root/"traversal-checkpoint"
        checkpoint.mkdir(mode=0o700)
        initialize(checkpoint,name="catalog-traversal-ci",archive=archive_path,now=self.now)
        return checkpoint, archive_path, windows, final_path

    def test_three_window_seed_read_only_and_preserves_originals(self):
        from intelligence.catalog_census_coordinator import adopt_windows
        from intelligence.research_live_pilot import PilotLedger
        root, archive, windows, final = self.traversal_fixture()
        files = [archive, final, self.root/"seed-1.sqlite", self.root/"seed-2.sqlite"]
        files.extend(p for w in windows for p in w.iterdir())
        before = {p:(p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in files}
        with closing(PilotLedger(final,read_only=True)) as historical:
            self.assertEqual(historical.status()["next_page"],14)
            with self.assertRaises(sqlite3.OperationalError):
                historical.db.execute("UPDATE pilot SET next_page=15")
        result = adopt_windows(root,windows,final,now=self.now)
        self.assertEqual((result["pages_completed"],result["unique_products"],
                          result["next_page"],result["windows"]),(13,130,14,3))
        self.assertEqual((result["requests_observed"],result["requests_new"],
                          result["budget_charged"]),(13,0,13))
        self.assertFalse(result["coverage_verified"])
        self.assertFalse(result["recurrence_authorized"])
        self.assertIsNone(result["active"])
        self.assertEqual(status(root,now=self.now),result)
        self.assertEqual(tick(root,policy_path=root/"absent.json",now=self.now)["tick_state"],
                         "awaiting-recurring-policy")
        with self.assertRaises(ValueError):
            adopt_windows(root,windows,final,now=self.now)
        self.assertEqual(before,{p:(p.read_bytes(),stat.S_IMODE(p.stat().st_mode)) for p in files})

    def test_seed_conflicts_and_attempt_drift_block_before_claim(self):
        from intelligence.catalog_census_coordinator import adopt_windows
        root, archive, windows, final = self.traversal_fixture()
        marker = windows[2]/"attempt-005.json"
        original = marker.read_bytes()
        changed = json.loads(original)
        changed["at"] -= 1  # still chronologically valid, but not the exact ledger reservation
        marker.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError,"Final seed ledger differs"):
            adopt_windows(root,windows,final,now=self.now)
        marker.write_bytes(original)
        (root/"window-0003").mkdir()
        with self.assertRaisesRegex(ValueError,"Existing seed destination"):
            adopt_windows(root,windows,final,now=self.now)
        (root/"window-0003").rmdir()
        # A closed final ledger must agree with all copied pages and the next boundary.
        with closing(sqlite3.connect(final)) as db, db:
            db.execute("UPDATE pilot SET next_page=15")
        with self.assertRaisesRegex(ValueError,"Exact final closed seed ledger"):
            adopt_windows(root,windows,final,now=self.now)
        r = status(root,now=self.now)
        self.assertIsNone(r["active"])
        self.assertEqual(r["windows"],0)
        self.assertFalse((root/"window-0001").exists())

    def test_seed_copy_drift_retains_claim_without_advancing(self):
        from intelligence import catalog_census_coordinator as coordinator
        from intelligence.dropify_capture import durable
        root, archive, windows, final = self.traversal_fixture()
        original = (windows[2]/"page-013.json").read_bytes()
        def corrupt_copy(path, raw):
            durable(path, raw)
            if path.name == "page-013.json":
                path.write_bytes(b"corrupted fixture")
        with patch.object(coordinator,"durable",side_effect=corrupt_copy):
            with self.assertRaises(ValueError):
                coordinator.adopt_windows(root,windows,final,now=self.now)
        r = status(root,now=self.now)
        self.assertEqual(r["state"],"adopting")
        self.assertEqual(r["active"],{"kind":"historical-traversal"})
        self.assertEqual((r["windows"],r["next_page"],r["requests_new"]),(0,1,0))
        self.assertEqual((windows[2]/"page-013.json").read_bytes(),original)
        with self.assertRaises(ValueError):
            coordinator.adopt_windows(root,windows,final,now=self.now)

    def test_pristine_helpers_empty_only_and_canonical_source_ref(self):
        import hashlib
        from datetime import datetime, timezone
        from intelligence.dropify_bridge import BridgeArchive
        archive_path = self.root/"empty-bridge.sqlite"
        with closing(sqlite3.connect(archive_path)) as db:
            BridgeArchive(db)
        archive_path.chmod(0o600)
        digest = verify_empty_bridge(archive_path)
        self.assertEqual(digest, hashlib.sha256(archive_path.read_bytes()).hexdigest())
        commit = "a"*40
        ref = pristine_source_ref(checkpoint_name="catalog-ci",
                                  archive_sha256=digest, source_commit=commit)
        self.assertRegex(ref, r"\A[0-9a-f]{64}\Z")
        self.assertNotEqual(ref, commit)
        self.assertEqual(ref, pristine_source_ref(
            checkpoint_name="catalog-ci", archive_sha256=digest, source_commit=commit))
        self.assertNotEqual(ref, pristine_source_ref(
            checkpoint_name="catalog-ci", archive_sha256=digest, source_commit="b"*40))
        self.assertNotEqual(ref, pristine_source_ref(
            checkpoint_name="catalog-other", archive_sha256=digest, source_commit=commit))
        for bad in ({"archive_sha256": commit}, {"archive_sha256": "A"*64},
                    {"source_commit": "a"*64}, {"checkpoint_name": "other"}):
            kwargs = {"checkpoint_name": "catalog-ci", "archive_sha256": digest,
                      "source_commit": commit}
            kwargs.update(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pristine_source_ref(**kwargs)
        # One archived page makes the bridge non-pristine.
        with closing(sqlite3.connect(archive_path)) as db:
            BridgeArchive(db).ingest(self.raw({"run": "pilot-ci", "store": "1", "page": 1}),
                                     "ci", datetime.fromtimestamp(self.now, timezone.utc))
        with self.assertRaisesRegex(ValueError, "must be empty"):
            verify_empty_bridge(archive_path)

    def test_historical_read_only_refuses_sidecars(self):
        from intelligence.research_live_pilot import PilotLedger
        root, archive, windows, final = self.traversal_fixture()
        sidecar = Path(str(final)+"-journal")
        sidecar.write_bytes(b"uncertain fixture")
        with self.assertRaisesRegex(ValueError,"Closed canonical historical ledger"):
            PilotLedger(final,read_only=True)
        self.assertEqual(sidecar.read_bytes(),b"uncertain fixture")


if __name__=="__main__":
    unittest.main()
