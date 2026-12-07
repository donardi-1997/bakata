from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_live_guarded_boot_stop import restore_guard

MODULE="intelligence.research_live_guarded_boot_stop"


class GuardedBootStopTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name).resolve()/"state"
        root=patch(MODULE+".os.geteuid",return_value=0)
        root.start()
        self.addCleanup(root.stop)
        directory=patch(MODULE+"._directory")
        directory.start()
        self.addCleanup(directory.stop)

    def test_absent_state(self):
        with patch(MODULE+".EmergencyStop") as stop:
            self.assertEqual(restore_guard(self.state)["state"],"not-provisioned")
            stop.assert_not_called()

    def test_empty_and_lock_only(self):
        self.state.mkdir()
        with patch(MODULE+".EmergencyStop") as stop:
            self.assertEqual(restore_guard(self.state)["state"],"not-started")
            (self.state/"lifecycle.lock").touch()
            self.assertEqual(restore_guard(self.state)["state"],"not-started")
            stop.assert_not_called()

    def test_missing_stop_with_shape_evidence_fails(self):
        self.state.mkdir()
        (self.state/"shape-intent.json").write_text("broken")
        with patch(MODULE+".EmergencyStop") as stop:
            with self.assertRaises(ValueError):
                restore_guard(self.state)
            stop.assert_not_called()

    def test_restore_before_shape_parse_and_repeat(self):
        self.state.mkdir()
        (self.state/"stop").mkdir()
        (self.state/"shape-intent.json").write_text("broken")
        with patch(MODULE+".load_intent",return_value="exact-binding") as load, patch(MODULE+".EmergencyStop") as stop:
            stop.return_value.close.return_value={"state":"emergency-drop-verified","guard_retained":True}
            for _ in range(2):
                self.assertTrue(restore_guard(self.state)["guard_retained"])
            self.assertEqual(load.call_count,2)
            self.assertEqual(stop.return_value.close.call_count,2)
            stop.assert_called_with("exact-binding")

    def test_partial_or_corrupt_stop_fails(self):
        self.state.mkdir()
        (self.state/"stop").mkdir()
        with patch(MODULE+".load_intent",side_effect=ValueError("invalid intent")), patch(MODULE+".EmergencyStop") as stop:
            with self.assertRaises(ValueError):
                restore_guard(self.state)
            stop.assert_not_called()

    def test_failed_firewall_closure_propagates(self):
        self.state.mkdir()
        (self.state/"stop").mkdir()
        with patch(MODULE+".load_intent",return_value="exact-binding"), patch(MODULE+".EmergencyStop") as stop:
            stop.return_value.close.side_effect=RuntimeError("unconfirmed")
            with self.assertRaises(RuntimeError):
                restore_guard(self.state)


if __name__=="__main__":
    unittest.main()
