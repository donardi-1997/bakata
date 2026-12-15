"""D2b pair semantics for the historical boot stops; mocked firewall.

Both pinned intents absent (before they are placed in window B6) is a clean
not-provisioned pass that touches nothing. Exactly one present, or any
present intent invalid, fails closed before any EmergencyStop is built.
Both present and valid keeps the previous behaviour.
"""
import hashlib
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from intelligence.research_live_historical_stop import reconcile, validated

MODULE = "intelligence.research_live_historical_stop"
RUNS = ("pilot-1234123412341234", "pilot-5678567856785678")


class FakeStop:
    def __init__(self, binding):
        self.binding = binding
        self.table = "bk_stop_" + binding.run[-16:]
        self.verified = False
        self.closed = False

    def verify(self):
        self.verified = True
        return True

    def close(self):
        self.closed = True
        return {"state": "emergency-drop-verified", "guard_retained": True}


class HistoricalStopPairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def present_entries(self, digests=None):
        entries = []
        bindings = {}
        for i, run in enumerate(RUNS):
            state = self.root / str(i)
            state.mkdir()
            raw = b'{"schema":"bakata-live-stop-intent-v1"}'
            (state / "current.json").write_bytes(raw)
            digest = hashlib.sha256(raw).hexdigest()
            if digests is not None and digests[i] is not None:
                digest = digests[i]
            bridge = "bk-e" + run[-8:]
            entries.append((state, digest, run, bridge))
            bindings[state] = SimpleNamespace(run=run, bridge=bridge)
        return entries, bindings

    def absent_entries(self):
        return [
            (self.root / "missing-0", "0" * 64, RUNS[0], "bk-e" + RUNS[0][-8:]),
            (self.root / "missing-1", "0" * 64, RUNS[1], "bk-e" + RUNS[1][-8:]),
        ]

    def test_both_absent_passes_without_touching_anything(self):
        entries = self.absent_entries()
        with patch(MODULE + ".load_intent") as load, patch(MODULE + ".EmergencyStop") as stop:
            self.assertEqual(validated(entries), [])
            self.assertEqual(reconcile(entries), [])
            self.assertEqual(reconcile(entries, restore=True), [])
            load.assert_not_called()
            stop.assert_not_called()

    def test_exactly_one_absent_fails_closed(self):
        entries, bindings = self.present_entries()
        partials = (
            [entries[0], (self.root / "missing-1", entries[1][1], entries[1][2], entries[1][3])],
            [(self.root / "missing-0", entries[0][1], entries[0][2], entries[0][3]), entries[1]],
        )
        with patch(MODULE + ".load_intent", return_value=bindings[entries[0][0]]) as load, \
                patch(MODULE + ".EmergencyStop") as stop:
            for partial in partials:
                with self.subTest(partial=partial):
                    with self.assertRaisesRegex(ValueError, "Partial historical stop intents"):
                        reconcile(partial, restore=True)
            load.assert_not_called()
            stop.assert_not_called()

    def test_invalid_present_intent_fails_closed(self):
        entries, bindings = self.present_entries(digests=("0" * 64, None))
        entries = [entries[0], entries[1]]  # first digest is not the pin of its file
        with patch(MODULE + ".load_intent",
                   side_effect=lambda state: bindings[state]) as load, \
                patch(MODULE + ".EmergencyStop") as stop:
            with self.assertRaisesRegex(ValueError, "Historical stop intent mismatch"):
                reconcile(entries, restore=True)
            self.assertEqual(load.call_count, 1)
            stop.assert_not_called()

    def test_malformed_present_intent_fails_closed(self):
        entries, _ = self.present_entries()
        with patch(MODULE + ".load_intent", side_effect=ValueError("invalid intent")) as load, \
                patch(MODULE + ".EmergencyStop") as stop:
            with self.assertRaisesRegex(ValueError, "invalid intent"):
                reconcile(entries, restore=True)
            self.assertEqual(load.call_count, 1)
            stop.assert_not_called()

    def test_both_present_and_valid_keep_previous_behaviour(self):
        entries, bindings = self.present_entries()
        tables = ["bk_stop_" + run[-16:] for run in RUNS]
        created = []

        def build(binding):
            stop = FakeStop(binding)
            created.append(stop)
            return stop

        with patch(MODULE + ".load_intent", side_effect=lambda state: bindings[state]), \
                patch(MODULE + ".EmergencyStop", side_effect=build):
            self.assertEqual(reconcile(entries), tables)
            self.assertTrue(all(stop.verified and not stop.closed for stop in created))
            created.clear()
            self.assertEqual(reconcile(entries, restore=True), tables)
            self.assertTrue(all(stop.closed and stop.verified for stop in created))


if __name__ == "__main__":
    unittest.main()
