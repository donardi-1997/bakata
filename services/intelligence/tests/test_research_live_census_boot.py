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

    def page(self, name, run):
        state = self.root/name
        state.mkdir(parents=True)
        (state/"current.json").touch()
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
            self.assertEqual(len(boot.stops(self.root, restore=True, page_states=())), 2)
            for stop in instances.values():
                stop.close.assert_called_once()
                stop.verify.assert_called_once()
            self.assertEqual(boot.stops(self.root, active_run="pilot-"+"b"*16, page_states=()), ["bk_stop_"+"a"*16])
            instances["pilot-"+"a"*16].close.assert_not_called()
            with self.assertRaises(ValueError):
                boot.stops(self.root, restore=True, active_run="pilot-"+"b"*16, page_states=())

    def test_shape_without_intent_fails_closed(self):
        live = self.root/"window-0001"/"live"
        live.mkdir(parents=True)
        (live/"shape-intent.json").touch()
        with patch.object(boot, "private_directory"), patch.object(boot, "EmergencyStop") as stop:
            with self.assertRaisesRegex(ValueError, "without emergency intent"):
                boot.stops(self.root, restore=True, page_states=())
            stop.assert_not_called()

    def test_pages_stops_restore_in_existing_boot_graph(self):
        from types import SimpleNamespace
        runs = {}
        pages = []
        for name, run in (("live-egress-pages-4-13", "pilot-"+"c"*16),
                          ("live-egress-pages-5-13", "pilot-"+"d"*16)):
            state = self.page(name, run)
            pages.append(state)
            runs[state] = run
        instances = {}
        def make_stop(binding):
            stop = MagicMock()
            stop.table = "bk_stop_"+binding.run[-16:]
            instances[binding.run] = stop
            return stop
        with patch.object(boot, "private_directory"), \
                patch.object(boot, "protected_file", side_effect=lambda p: p.read_bytes()), \
                patch.object(boot, "load_intent", side_effect=lambda p: SimpleNamespace(run=runs[p])), \
                patch.object(boot, "EmergencyStop", side_effect=make_stop):
            tables = boot.stops(self.root, restore=True, page_states=tuple(pages))
            self.assertEqual(tables, ["bk_stop_"+"c"*16, "bk_stop_"+"d"*16])
            for stop in instances.values():
                stop.close.assert_called_once()
                stop.verify.assert_called_once()
            # Permanent pages stops are never excluded as the active run.
            self.assertEqual(
                boot.stops(self.root, active_run="pilot-"+"c"*16,
                           page_states=tuple(pages)),
                ["bk_stop_"+"c"*16, "bk_stop_"+"d"*16])

    def test_absent_pages_restore_only_tolerance_and_verify_requires_both(self):
        from types import SimpleNamespace
        missing = (self.root/"live-egress-pages-4-13",
                   self.root/"live-egress-pages-5-13")
        with patch.object(boot, "private_directory"), \
                patch.object(boot, "EmergencyStop") as stop:
            self.assertEqual(boot.stops(self.root, restore=True, page_states=missing), [])
            stop.assert_not_called()
            with self.assertRaisesRegex(ValueError, "Permanent pages stop intents absent"):
                boot.stops(self.root, page_states=missing)
            stop.assert_not_called()

    def test_partial_pages_pair_fails_closed_in_both_modes(self):
        from types import SimpleNamespace
        present = self.page("live-egress-pages-4-13", "pilot-"+"c"*16)
        pair = (present, self.root/"live-egress-pages-5-13")
        with patch.object(boot, "private_directory"), \
                patch.object(boot, "load_intent", return_value=SimpleNamespace(run="pilot-"+"c"*16)), \
                patch.object(boot, "EmergencyStop") as stop:
            for restore in (True, False):
                with self.subTest(restore=restore), \
                        self.assertRaisesRegex(ValueError, "Partial permanent pages"):
                    boot.stops(self.root, restore=restore, page_states=pair)
            stop.assert_not_called()

    def test_pages_table_duplicate_of_window_fails_closed(self):
        from types import SimpleNamespace
        first = self.intent(1, "pilot-"+"a"*16)
        pages = (self.page("live-egress-pages-4-13", "pilot-"+"a"*16),
                 self.page("live-egress-pages-5-13", "pilot-"+"d"*16))
        bindings = {first: "pilot-"+"a"*16,
                    pages[0]: "pilot-"+"a"*16, pages[1]: "pilot-"+"d"*16}
        def make_stop(binding):
            stop = MagicMock()
            stop.table = "bk_stop_"+binding.run[-16:]
            return stop
        with patch.object(boot, "private_directory"), \
                patch.object(boot, "protected_file", side_effect=lambda p: p.read_bytes()), \
                patch.object(boot, "load_intent",
                             side_effect=lambda p: SimpleNamespace(run=bindings[p])), \
                patch.object(boot, "EmergencyStop", side_effect=make_stop):
            with self.assertRaisesRegex(ValueError, "Duplicate recurrent stop"):
                boot.stops(self.root, restore=True, page_states=pages)

    def test_pages_restore_with_real_emergency_stop_exact_rules(self):
        import json as json_module
        from intelligence.research_live_egress import EgressBinding
        from intelligence.research_live_stop import EmergencyStop as RealStop
        pages = []
        bindings = {}
        for name, run, bridge in (
                ("live-egress-pages-4-13", "pilot-"+"c"*16, "bk-e"+"c"*8),
                ("live-egress-pages-5-13", "pilot-"+"d"*16, "bk-e"+"d"*8)):
            state = self.page(name, run)
            pages.append(state)
            bindings[state] = EgressBinding(
                bridge, "ens5", "10.252.217.0/24", "10.252.217.2", "8.8.8.8", run)
        registry = {}
        rows_by_table = {}
        payloads = []
        def execute(args, payload=None):
            if args == ["-f", "-"]:
                payloads.append(payload)
                table = payload.decode("ascii").splitlines()[0].split()[-1]
                rows_by_table[table] = registry[table].expected()
                return ""
            if args == ["-j", "list", "tables"]:
                rows = [{"table": {"family": "inet", "name": table}}
                        for table in rows_by_table]
            else:
                rows = rows_by_table.get(args[-1], [])
            return json_module.dumps(
                {"nftables": [{"metainfo": {"json_schema_version": 1}}] + rows})
        def factory(binding):
            stop = RealStop(binding, execute)
            registry[stop.table] = stop
            return stop
        with patch("intelligence.research_live_stop.os.geteuid", return_value=0), \
                patch.object(boot, "private_directory"), \
                patch.object(boot, "load_intent", side_effect=lambda p: bindings[p]), \
                patch.object(boot, "EmergencyStop", side_effect=factory):
            tables = boot.stops(self.root, restore=True, page_states=tuple(pages))
        self.assertEqual(tables, ["bk_stop_"+"c"*16, "bk_stop_"+"d"*16])
        self.assertEqual(len(payloads), 2)
        for payload in payloads:
            self.assertTrue(payload.startswith(b"create table inet bk_stop_"))
            self.assertEqual(payload.count(b" drop\n"), 4)
            self.assertNotIn(b"flush", payload)
            self.assertNotIn(b"delete", payload)


if __name__ == "__main__":
    unittest.main()
