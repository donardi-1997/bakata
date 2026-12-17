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
        for body, allowed in [(b'{"ses_test":{"type":"idle"}}', True),
                              (b'{}', False), (b'{"ses_test":{"type":"busy"}}', False),
                              (b'<html>', False)]:
            with self.subTest(body=body), patch.object(bbr_opencode.subprocess, "run") as run:
                run.return_value.stdout = body
                if allowed:
                    bbr_opencode.require_idle("unused", "ses_test")
                else:
                    with self.assertRaises(ValueError):
                        bbr_opencode.require_idle("unused", "ses_test")

    def test_duplicate_status_keys_rejected(self):
        with patch.object(bbr_opencode.subprocess, "run") as run:
            run.return_value.stdout = b'{"ses_test":{"type":"busy"},"ses_test":{"type":"idle"}}'
            with self.assertRaises(ValueError):
                bbr_opencode.require_idle("unused", "ses_test")


if __name__ == "__main__":
    unittest.main()
