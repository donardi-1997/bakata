from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from intelligence import research_live_census_boot as boot


class CensusBootStopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def intent(self, n, run):
        window = self.root/f"window-{n:04d}"
        state = window/"live"/"egress"
        state.mkdir(parents=True)
        (state/"current.json").touch()
        (window/"run.json").write_text('{"run":"'+run+'"}')
        return state

    def test_restore_all_before_docker_and_skip_only_active_during_verification(self):
        from types import SimpleNamespace
        first = self.intent(1, "pilot-"+"a"*16)
        second = self.intent(2, "pilot-"+"b"*16)
        (self.root/"window-0003").mkdir()  # historical only
        instances = {}
        def make_stop(binding):
            stop = MagicMock()
            stop.table = "bk_stop_"+binding.run[-16:]
            instances[binding.run] = stop
            return stop
        with patch.object(boot, "private_directory"), patch.object(boot, "protected_file", side_effect=lambda p:p.read_bytes()), patch.object(boot, "load_intent", side_effect=lambda p:SimpleNamespace(run="pilot-"+("a" if p==first else "b")*16)), patch.object(boot, "EmergencyStop", side_effect=make_stop):
            self.assertEqual(len(boot.stops(self.root, restore=True)), 2)
            for stop in instances.values():
                stop.close.assert_called_once()
                stop.verify.assert_called_once()
            self.assertEqual(boot.stops(self.root, active_run="pilot-"+"b"*16), ["bk_stop_"+"a"*16])
            instances["pilot-"+"a"*16].close.assert_not_called()
            with self.assertRaises(ValueError):
                boot.stops(self.root, restore=True, active_run="pilot-"+"b"*16)

    def test_shape_without_intent_fails_closed(self):
        live = self.root/"window-0001"/"live"
        live.mkdir(parents=True)
        (live/"shape-intent.json").touch()
        with patch.object(boot, "private_directory"), patch.object(boot, "EmergencyStop") as stop:
            with self.assertRaisesRegex(ValueError, "without emergency intent"):
                boot.stops(self.root, restore=True)
            stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
