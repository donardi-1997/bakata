"""D2b pair semantics for the historical boot stops; mocked firewall.

Verify-only (the default) requires both verified intents: a wholly absent
pair fails closed exactly like a partial pair or an invalid intent. Only
the restore path tolerates both intents absent (before they are placed in
window B6) as a clean not-provisioned pass that touches nothing. Presence
detection propagates every OSError other than FileNotFoundError.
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

    def test_both_absent_is_restore_only_and_touches_nothing(self):
        entries = self.absent_entries()
        with patch(MODULE + ".load_intent") as load, patch(MODULE + ".EmergencyStop") as stop:
            # Verify-only is strict by default: an absent pair fails closed
            # before anything is returned or mutated.
            with self.assertRaisesRegex(ValueError, "Historical stop intents absent"):
                validated(entries)
            with self.assertRaisesRegex(ValueError, "Historical stop intents absent"):
                validated(entries, allow_absent=False)
            with self.assertRaisesRegex(ValueError, "Historical stop intents absent"):
                reconcile(entries)
            with self.assertRaisesRegex(ValueError, "Historical stop intents absent"):
                reconcile(entries, restore=False)
            # Only the restore path tolerates the wholly absent pair.
            self.assertEqual(validated(entries, allow_absent=True), [])
            self.assertEqual(reconcile(entries, restore=True), [])
            load.assert_not_called()
            stop.assert_not_called()

    def test_presence_errors_propagate_without_mutation(self):
        class RaisingPath:
            def __init__(self, error):
                self.error = error

            def lstat(self):
                raise self.error

        for error in (PermissionError("denied"), NotADirectoryError("not a directory")):
            entries = [
                (RaisingPath(error), "0" * 64, RUNS[0], "bk-e" + RUNS[0][-8:]),
                (RaisingPath(error), "0" * 64, RUNS[1], "bk-e" + RUNS[1][-8:]),
            ]
            for restore in (False, True):
                with self.subTest(error=type(error).__name__, restore=restore), \
                        patch(MODULE + ".load_intent") as load, \
                        patch(MODULE + ".EmergencyStop") as stop:
                    with self.assertRaises(type(error)):
                        reconcile(entries, restore=restore)
                    load.assert_not_called()
                    stop.assert_not_called()
        # One absent state does not mask an inspection error on the other.
        entries = [
            (self.root / "missing-0", "0" * 64, RUNS[0], "bk-e" + RUNS[0][-8:]),
            (RaisingPath(PermissionError("denied")), "0" * 64, RUNS[1], "bk-e" + RUNS[1][-8:]),
        ]
        with patch(MODULE + ".load_intent") as load, patch(MODULE + ".EmergencyStop") as stop:
            with self.assertRaisesRegex(PermissionError, "denied"):
                reconcile(entries, restore=True)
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
                for restore in (False, True):
                    with self.subTest(partial=partial, restore=restore):
                        with self.assertRaisesRegex(ValueError, "Partial historical stop intents"):
                            reconcile(partial, restore=restore)
            load.assert_not_called()
            stop.assert_not_called()

    def test_invalid_present_intent_fails_closed(self):
        entries, bindings = self.present_entries(digests=("0" * 64, None))
        entries = [entries[0], entries[1]]  # first digest is not the pin of its file
        for restore in (False, True):
            with self.subTest(restore=restore), \
                    patch(MODULE + ".load_intent",
                          side_effect=lambda state: bindings[state]) as load, \
                    patch(MODULE + ".EmergencyStop") as stop:
                with self.assertRaisesRegex(ValueError, "Historical stop intent mismatch"):
                    reconcile(entries, restore=restore)
                self.assertEqual(load.call_count, 1)
                stop.assert_not_called()

    def test_malformed_present_intent_fails_closed(self):
        entries, _ = self.present_entries()
        for restore in (False, True):
            with self.subTest(restore=restore), \
                    patch(MODULE + ".load_intent", side_effect=ValueError("invalid intent")) as load, \
                    patch(MODULE + ".EmergencyStop") as stop:
                with self.assertRaisesRegex(ValueError, "invalid intent"):
                    reconcile(entries, restore=restore)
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
