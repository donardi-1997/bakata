"""Offline MVP worker contract tests; no GitHub or OpenCode calls."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bbr_worker
import bbr_opencode


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.args = dict(cli="unused", session="ses_test", model="test/free")

    def test_stop_precedes_network(self):
        (self.root / "bbr.stop").touch()
        with patch.object(bbr_worker.bab, "validate_root", return_value=self.root), \
             patch.object(bbr_worker.bbr_discover, "discover") as discover:
            self.assertEqual(bbr_worker.cycle(self.root, **self.args)["status"], "stopped")
            discover.assert_not_called()

    def test_dry_run_never_dispatches(self):
        with patch.object(bbr_worker.bab, "validate_root", return_value=self.root), \
             patch.object(bbr_worker.bbr_identity, "load_policy", return_value={}), \
             patch.object(bbr_worker.bbr_discover, "discover", return_value={
                 "status": "scan-complete", "results": [{"status": "validated", "id": "test"}]}), \
             patch.object(bbr_worker.bbr_opencode, "dispatch") as dispatch, \
             patch.object(bbr_worker.bbr_publish, "publish") as publish:
            self.assertEqual(bbr_worker.cycle(self.root, **self.args)["results"], [])
            dispatch.assert_not_called()
            publish.assert_not_called()

    def test_idle_explicit(self):
        import json
        valid = dict(id="ses_test", title="A2", outcome="succeeded",
                     time=dict(busy=100, idle=200))
        cases = [
            ({"data": [valid]}, True),
            ({"data": []}, False),
            ({"data": [valid, valid]}, False),
            ({"data": [dict(valid, time=dict(busy=300, idle=200))]}, False),
            ({"data": [dict(valid, time=dict(busy=True, idle=200))]}, False),
            ({"data": [dict(valid, parentID="ses_parent")]}, False),
            ({"data": [dict(valid, title="A3")]}, False),
            ({"data": [dict(valid, outcome="failed")]}, False),
            ({}, False),
        ]
        for body, allowed in cases:
            with self.subTest(body=body), patch.object(bbr_opencode.subprocess, "run") as run:
                run.return_value.stdout = json.dumps(body).encode()
                if allowed:
                    bbr_opencode.require_idle("unused", "ses_test")
                    self.assertEqual(run.call_args.args[0], ["unused", "api", "session.list"])
                else:
                    with self.assertRaises(ValueError):
                        bbr_opencode.require_idle("unused", "ses_test")

    def test_malformed_status_rejected(self):
        for body in (b'<html>', b'{"data":[],"data":[]}'):
            with self.subTest(body=body), patch.object(bbr_opencode.subprocess, "run") as run:
                run.return_value.stdout = body
                with self.assertRaises(ValueError):
                    bbr_opencode.require_idle("unused", "ses_test")


if __name__ == "__main__":
    unittest.main()
