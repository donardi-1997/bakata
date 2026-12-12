"""Dispatcher admission tests; no live host/service mutations."""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

if os.name == "posix":
    import bakata_c1_dispatch_admission as d

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix", "POSIX admission")
class DispatchAdmissionTests(unittest.TestCase):
    def row(self, name):
        base = str(d.UNIT_DIR / (name + ".d") / d.admission.GUARD_DROPIN)
        extra = str(d.UNIT_DIR / (name + ".d") / d.DROPIN)
        return dict(LoadState="loaded", ActiveState="inactive", SubState="dead",
                    Job="0", UnitFileState="static",
                    FragmentPath=str(d.UNIT_DIR / name),
                    DropInPaths=base + " " + extra if name in d.ROUTES else
                    base if name in d.admission.GUARDED_UNITS else "",
                    NeedDaemonReload="no")

    def command_row(self, name):
        start, stop = d.ROUTES[name]
        def value(op):
            return ("{ path=/usr/bin/python3 ; argv[]=" + d.DISPATCH + " " + op
                    + " ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"
                    if op else "")
        return dict(Type="oneshot", User="root", Group="", DynamicUser="no",
                    RemainAfterExit="no" if start == "scheduler" else "yes",
                    ExecStart=value(start), ExecStop=value(stop), ExecStartPre="",
                    ExecStartPost="", ExecCondition="", ExecReload="", ExecStopPost="")

    @staticmethod
    def encoded(row):
        return ("\n".join(k + "=" + v for k, v in row.items()) + "\n").encode()

    def test_exact_source_pins_outside_mutable_package(self):
        source = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                         text=True).strip()
        pins = d.pinned_independent(ROOT, source)
        self.assertEqual(len(pins), 11)
        destinations = {p for p, _ in d.admission.package.sources().values()}
        self.assertFalse(set(pins) & destinations)
        for path, target in d.independent_sources().items():
            raw = (ROOT / path).read_bytes()
            self.assertEqual(pins[str(target)]["sha256"], d.admission.sha(raw))

    def test_exact_loaded_dropins_only(self):
        for name in d.admission.UNITS:
            self.assertEqual(d.unit_row(self.row(name), name), self.row(name))
        name = next(iter(d.ROUTES))
        for changes in ({"DropInPaths": ""}, {"DropInPaths": self.row(name)["DropInPaths"] + " /tmp/foreign.conf"},
                        {"FragmentPath": "/tmp/foreign.service"}, {"ActiveState": "active"},
                        {"NeedDaemonReload": "yes"}, {"Job": "3"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                d.unit_row(dict(self.row(name), **changes), name)

    def test_effective_commands_are_pinned(self):
        def command(*args):
            return self.encoded(self.command_row(args[-1])) if args[1] == "show" else b"definition"
        result = d.collect_routes(command)
        self.assertEqual(set(result), set(d.ROUTES))
        for name in result:
            self.assertEqual(result[name]["commands"], self.command_row(name))

    def test_old_entrypoint_extra_exec_and_wrong_identity_refused(self):
        for changes in ({"ExecStart": "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 /old.py ; ignore_errors=no ; }"},
                        {"ExecStartPost": "/foreign"}, {"ExecReload": "/foreign"},
                        {"User": "ubuntu"}, {"Type": "simple"}, {"DynamicUser": "yes"},
                        {"ExecStop": "/foreign"}):
            def command(*args):
                row = self.command_row(args[-1])
                if args[-1] == "bakata-prod-runtime.service":
                    row.update(changes)
                return self.encoded(row)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                d.collect_routes(command)
        start = self.command_row("bakata-prod-runtime.service")["ExecStart"]
        for value in (start + " " + start, start.replace("ignore_errors=no", "ignore_errors=yes"),
                      start.replace(" boot ;", " boot --base /tmp ;")):
            with self.assertRaises(ValueError):
                d.require_exec(value, "boot")

    def test_show_requests_empty_properties_and_never_invents_missing_values(self):
        names = ("User", "ExecStartPre", "ExecCondition")
        def command(*args):
            self.assertEqual(args, ("/usr/bin/systemctl", "show", "--all",
                                    "--property=User", "--property=ExecStartPre",
                                    "--property=ExecCondition", "fixture.service"))
            return b"User=root\nExecStartPre=\nExecCondition=\n"
        self.assertEqual(d.show(command, "fixture.service", names),
                         {"User": "root", "ExecStartPre": "", "ExecCondition": ""})
        with self.assertRaisesRegex(ValueError, "properties-missing:User"):
            d.show(lambda *args: b"ExecStartPre=\n", "fixture.service", names)
        with self.assertRaisesRegex(ValueError, "bus-unit-path"):
            d.show(lambda *args: b"User=root\n", "fixture.service", names)

    def test_omitted_exec_arrays_require_typed_empty_bus_evidence(self):
        names = ("User", "ExecStart", "ExecStartPre", "ExecCondition")
        name = "fixture.service"
        object_path = "/org/freedesktop/systemd1/unit/fixture_2eservice"
        baseline = b"User=root\nExecStart=reviewed\n"
        calls = []
        def run(*args):
            calls.append(args)
            if args[0] == "/usr/bin/systemctl":
                return baseline
            self.assertEqual(args[:3], ("/usr/bin/busctl", "--system", "--no-pager"))
            if args[3] == "call":
                self.assertEqual(args[4:], (d.SYSTEMD_BUS, "/org/freedesktop/systemd1",
                                 d.SYSTEMD_BUS + ".Manager", "GetUnit", "s", name))
                return ('o "' + object_path + '"\n').encode()
            self.assertEqual(args[4:6], (d.SYSTEMD_BUS, object_path))
            if args[-1] == "Id":
                return b's "fixture.service"\n'
            self.assertIn(args[-1], ("ExecStartPre", "ExecCondition"))
            self.assertEqual(args[-2], d.SYSTEMD_BUS + ".Service")
            return b"a(sasbttttuii) 0\n"
        self.assertEqual(d.show(run, name, names), dict(User="root", ExecStart="reviewed",
                         ExecStartPre="", ExecCondition=""))
        self.assertEqual(sum(c[0] == "/usr/bin/systemctl" for c in calls), 2)
        for payload in (b"a(sasbttttuii) 1\n", b"as 0\n", b"", b"a(sasbttttuii) 0 extra\n"):
            def bad(*args):
                return payload if args[-1] == "ExecStartPre" and args[0].endswith("busctl") else run(*args)
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "not-proven-empty"):
                d.show(bad, name, names)
        def wrong_id(*args):
            return b's "foreign.service"\n' if args[-1] == "Id" else run(*args)
        with self.assertRaisesRegex(ValueError, "bus-unit-identity"):
            d.show(wrong_id, name, names)
        def missing_start(*args):
            return b"User=root\n"
        with self.assertRaisesRegex(ValueError, "properties-missing:ExecStart"):
            d.show(missing_start, name, names)

    def test_show_refuses_rendering_drift_during_bus_observation(self):
        names = ("User", "ExecStartPre")
        outputs = iter((b"User=root\n", b"User=foreign\n"))
        def command(*args):
            if args[0].endswith("systemctl"):
                return next(outputs)
            if args[3] == "call":
                return b'o "/org/freedesktop/systemd1/unit/fixture_2eservice"\n'
            if args[-1] == "Id":
                return b's "fixture.service"\n'
            return b"a(sasbttttuii) 0\n"
        with self.assertRaisesRegex(ValueError, "properties-drift"):
            d.show(command, "fixture.service", names)

    def test_property_duplicate_or_missing_refused(self):
        for raw in (b"Type=oneshot\nType=oneshot\n", b"Unknown=yes\n", b""):
            with self.assertRaises(ValueError):
                d.properties(raw, ("Type",))

    def writer_command(self, *args):
        operation = args[1]
        if operation == "list-unit-files":
            return b"fixture.service enabled enabled\nfixture.timer disabled enabled\nfixture.path disabled enabled\nfixture.socket enabled enabled\n"
        if operation == "list-units":
            return b"fixture.service loaded active running Fixture\nfixture.timer loaded inactive dead Fixture\nfixture.path loaded inactive dead Fixture\nfixture.socket loaded active listening Fixture\n"
        if operation == "cat":
            return ("definition:" + args[-1]).encode()
        if operation == "show":
            return b"fixture.service\n"
        if operation == "list-jobs":
            return b""
        raise AssertionError(args)

    def test_writer_inventory_pins_active_services_and_triggers(self):
        with patch.object(d.host, "cron_evidence", return_value={"fixture": "digest"}):
            result = d.collect_writers(self.writer_command)
        self.assertEqual(len(result["loaded"]), 4)
        self.assertEqual(result["loaded"]["fixture.socket"]["triggers"], ["fixture.service"])
        self.assertIn("definition_sha256", result["loaded"]["fixture.service"])
        self.assertEqual(result["cron_sha256"], {"fixture": "digest"})

    def test_active_timer_path_and_pending_job_refused(self):
        for old, new in ((b"fixture.timer loaded inactive dead", b"fixture.timer loaded active waiting"),
                         (b"fixture.path loaded inactive dead", b"fixture.path loaded active waiting"),
                         (b"fixture.service loaded active running", b"fixture.service loaded activating start")):
            def command(*args):
                return self.writer_command(*args).replace(old, new)
            with self.assertRaises(ValueError):
                d.collect_writers(command)
        def pending(*args):
            return b"1 fixture.service start running\n" if args[1] == "list-jobs" else self.writer_command(*args)
        with self.assertRaisesRegex(ValueError, "pending-jobs"):
            d.collect_writers(pending)

    def test_review_binds_all_six_inventory_groups(self):
        now = dt.datetime.now(dt.timezone.utc)
        row = dict(schema=d.SCHEMA, host=d.admission.upstream.HOST, review="fixture",
                   source_commit="a"*40, archive_sha256="b"*64, machine_sha256="c"*64,
                   issued_at=(now-dt.timedelta(minutes=1)).isoformat(),
                   expires_at=(now+dt.timedelta(hours=1)).isoformat(),
                   expected={key: {} for key in d.KEYS})
        kw = dict(source="a"*40, digest="b"*64, machine="c"*64, now=now)
        d.validate_review(row, **kw)
        for key in d.KEYS:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "inventory"):
                d.validate_review(dict(row, expected={k: {} for k in d.KEYS-{key}}), **kw)
        with self.assertRaises(ValueError):
            d.validate_review(row, **dict(kw, now=now+dt.timedelta(hours=2)))

    def test_observe_holds_both_locks_and_rechecks_complete_inventory(self):
        now = dt.datetime.now(dt.timezone.utc)
        archive = b"fixture"
        digest = d.admission.sha(archive)
        row = dict(schema=d.SCHEMA, host=d.admission.upstream.HOST, review="fixture",
                   source_commit="a"*40, archive_sha256=digest, machine_sha256="c"*64,
                   issued_at=(now-dt.timedelta(minutes=1)).isoformat(),
                   expires_at=(now+dt.timedelta(hours=1)).isoformat(),
                   expected={key: {} for key in d.KEYS})
        raw = json.dumps(row).encode()
        events = []
        @contextlib.contextmanager
        def lease():
            events.append("lease")
            try:
                yield 1
            finally:
                events.pop()
        @contextlib.contextmanager
        def operations():
            self.assertEqual(events, ["lease"])
            events.append("operations")
            try:
                yield
            finally:
                events.pop()
        def collect(*args):
            self.assertEqual(events, ["lease", "operations"])
            return {}
        with contextlib.ExitStack() as stack:
            for obj, name, kwargs in (
                (d, "exclusive_lease", {"side_effect": lease}),
                (d, "operations_lease", {"side_effect": operations}),
                (d.admission, "require_identity", {"return_value": "c"*64}),
                (d.admission.package, "verify_archive", {}),
                (d, "pinned_independent", {"return_value": {}}),
                (d, "read_review", {"return_value": raw}),
                (d, "collect_independent", {"side_effect": collect}),
                (d, "collect_units", {"side_effect": collect}),
                (d, "collect_routes", {"side_effect": collect}),
                (d.admission, "collect_containers", {"side_effect": collect}),
                (d.admission, "collect_files", {"side_effect": collect}),
                (d, "collect_writers", {"side_effect": collect}),
            ):
                stack.enter_context(patch.object(obj, name, **kwargs))
            kw = dict(repository=ROOT, source="a"*40, archive=archive, digest=digest)
            result = d.observe(**kw)
            for key in ("installation_authorized", "installation_performed",
                        "activation_authorized", "deployment_authorized"):
                self.assertIs(result[key], False)
            for collector in (d.collect_independent, d.collect_units, d.collect_routes,
                              d.admission.collect_containers, d.admission.collect_files, d.collect_writers):
                self.assertEqual(collector.call_count, 2)
            d.collect_writers.side_effect = [{}, {"drift": True}]
            with self.assertRaisesRegex(ValueError, "inventory-drift"):
                d.observe(**kw)
            self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
