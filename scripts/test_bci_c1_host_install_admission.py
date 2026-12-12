"""Native admission contract tests; no live host or Docker/systemd commands."""
from contextlib import nullcontext
import datetime as dt
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if os.name == "posix":
    import bakata_c1_host_install_admission as admission


@unittest.skipUnless(os.name == "posix", "POSIX host admission")
class HostInstallAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 11, 23, tzinfo=dt.timezone.utc)
        self.source = "a" * 40
        self.digest = "b" * 64
        self.machine = "c" * 64
        self.expected = {"units": {}, "containers": {}, "files": {}}
        self.row = {
            "schema": admission.SCHEMA, "host": admission.upstream.HOST,
            "machine_sha256": self.machine, "review": "reviewed fixture",
            "source_commit": self.source, "archive_sha256": self.digest,
            "issued_at": (self.now - dt.timedelta(minutes=1)).isoformat(),
            "expires_at": (self.now + dt.timedelta(hours=1)).isoformat(),
            "expected": self.expected,
        }
        self.unit = dict(LoadState="loaded", ActiveState="inactive", SubState="dead",
                         Job="0", UnitFileState="static",
                         FragmentPath="/etc/systemd/system/example.service",
                         DropInPaths="", NeedDaemonReload="no")

    def validate(self, row=None, **changes):
        values = dict(source=self.source, digest=self.digest, machine=self.machine, now=self.now)
        values.update(changes)
        return admission.validate_authorization(self.row if row is None else row, **values)

    def unit_bytes(self, **changes):
        values = dict(self.unit, **changes)
        return ("\n".join(k + "=" + v for k, v in values.items()) + "\n").encode()

    def test_exact_time_limited_approval(self):
        self.assertEqual(self.validate(), self.row)
        for changed in (dict(source="d" * 40), dict(digest="d" * 64),
                        dict(machine="d" * 64), dict(now=self.now + dt.timedelta(hours=1))):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.validate(**changed)
        for changed in (dict(host="another-host"), dict(review=" "),
                        dict(expires_at=(self.now + dt.timedelta(days=2)).isoformat())):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.validate(dict(self.row, **changed))

    def test_duplicate_json_rejected(self):
        with self.assertRaises(ValueError):
            admission.parse(b'{"host":"one","host":"two"}')

    def test_units_fail_closed(self):
        name = "bakata-prod-runtime.service"
        self.assertEqual(admission.unit_row(self.unit_bytes(), name), self.unit)
        for change in (dict(ActiveState="active"), dict(SubState="running"), dict(Job="42"),
                       dict(NeedDaemonReload="yes"), dict(LoadState="not-found"),
                       dict(DropInPaths="/tmp/foreign.conf")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "not-quiescent"):
                admission.unit_row(self.unit_bytes(**change), name)
        with self.assertRaisesRegex(ValueError, "unit-properties"):
            admission.unit_row(self.unit_bytes() + b"Job=0\n", name)

    def test_only_known_nginx_dropin(self):
        path = "/etc/systemd/system/nginx.service.d/bakata-runtime.conf"
        self.assertEqual(admission.unit_row(self.unit_bytes(DropInPaths=path),
                                           "nginx.service")["DropInPaths"], path)
        with self.assertRaises(ValueError):
            admission.unit_row(self.unit_bytes(DropInPaths=path), "cron.service")
        with self.assertRaises(ValueError):
            admission.unit_row(self.unit_bytes(DropInPaths=path + " /tmp/foreign.conf"),
                               "nginx.service")

    def test_containers_refuse_restart_and_running(self):
        ident = "d" * 64
        row = dict(id=ident, running=False, status="exited", restart="no")
        self.assertEqual(admission.container_row(json.dumps(row).encode(), ident), row)
        for change in (dict(running=True), dict(restart="always"), dict(status="paused"),
                       dict(id="e" * 64)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                admission.container_row(json.dumps(dict(row, **change)).encode(), ident)

    def test_container_inventory_must_stay_exact(self):
        ident = "d" * 64
        row = dict(id=ident, running=False, status="exited", restart="no")
        responses = [(ident + "\n").encode(), json.dumps(row).encode(),
                     (ident + "\n" + "e" * 64 + "\n").encode()]
        with self.assertRaisesRegex(ValueError, "inventory-drift"):
            admission.collect_containers(lambda *args: responses.pop(0))

    def test_complete_inventory_pinned(self):
        admission.require_match(self.row, self.expected)
        with self.assertRaisesRegex(ValueError, "inventory-drift"):
            admission.require_match(self.row, dict(self.expected, files={"foreign": None}))
        with self.assertRaisesRegex(ValueError, "inventory-drift"):
            admission.require_match(self.row, dict(self.expected, extra={}))

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and
                         os.geteuid() == 0 and os.getegid() == 0, "root fixture metadata")
    def test_installed_file_metadata_and_links(self):
        # /run and its real ancestors must pass native custody. No mock.
        with tempfile.TemporaryDirectory(dir="/run", prefix="c1-native-admission-") as tmp:
            root = Path(tmp)
            path = root / "file"
            self.assertIsNone(admission.installed_file(path))
            path.write_bytes(b"old")
            path.chmod(0o640)
            self.assertEqual(admission.installed_file(path),
                             dict(sha256=admission.sha(b"old"), bytes=3,
                                  mode="0640", uid=0, gid=0))
            alias = root / "alias"
            os.link(path, alias)
            with self.assertRaises(ValueError):
                admission.installed_file(path)
            alias.unlink()
            alias.symlink_to(path)
            with self.assertRaises(OSError):
                admission.installed_file(alias)
            alias.unlink()
            path.chmod(0o666)
            with self.assertRaises(ValueError):
                admission.installed_file(path)
            path.chmod(0o640)
            os.chown(path, 65534, 65534)
            with self.assertRaises(ValueError):
                admission.installed_file(path)
            os.chown(path, 0, 0)
            os.setxattr(path, "user.bakata_fixture", b"fixture")
            with self.assertRaises(ValueError):
                admission.installed_file(path)
            os.removexattr(path, "user.bakata_fixture")
            root.chmod(0o777)
            try:
                with self.assertRaisesRegex(ValueError, "unsafe-parent"):
                    admission.installed_file(path)
            finally:
                root.chmod(0o700)
            self.assertEqual(admission.installed_file(path)["mode"], "0640")

            # The same mandatory root fixture now exercises real custody of
            # the independent guard file. Only its process execution is mocked;
            # the native path is never consulted on this runner.
            guard = root / "check.py"
            raw = (Path(__file__).resolve().parents[1] /
                   "infra/c1-package-guard/check.py").read_bytes()
            guard.write_bytes(raw)
            guard.chmod(0o644)
            with patch.object(admission.outer, "PACKAGE_GUARD", guard), \
                 patch.object(admission.outer.subprocess, "run") as run:
                run.return_value.returncode = 0
                admission.outer.require_package_clear()
                self.assertEqual(run.call_args.kwargs["input"], raw)
                self.assertEqual(run.call_args.args[0], ("/usr/bin/python3", "-I", "-B", "-"))
                run.reset_mock()
                guard.write_bytes(raw + b"\n")
                with self.assertRaises(admission.outer.PackageGuardError):
                    admission.outer.require_package_clear()
                run.assert_not_called()
                guard.write_bytes(raw)
                run.return_value.returncode = 2
                with self.assertRaises(admission.outer.PackageGuardError):
                    admission.outer.require_package_clear()
                run.assert_called_once()
                run.reset_mock()
                guard.unlink()
                guard.symlink_to(root / "missing")
                with self.assertRaises(admission.outer.PackageGuardError):
                    admission.outer.require_package_clear()
                run.assert_not_called()


            # Native lock custody and exclusive acquisition, isolated /run.
            import fcntl
            import bakata_c1_dispatch_admission as dispatch
            lease = root / "dispatch.lock"
            with patch.object(dispatch, "STATE", root), \
                 patch.object(dispatch, "LEASE", lease):
                with self.assertRaises(FileNotFoundError):
                    with dispatch.exclusive_lease():
                        self.fail("missing lease admitted")
                self.assertFalse(lease.exists())
                lease.touch(mode=0o600)
                lease.chmod(0o600)
                with lease.open("rb") as other:
                    fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    with self.assertRaisesRegex(ValueError, "lease-busy"):
                        with dispatch.exclusive_lease():
                            self.fail("writer overlapped shared lease")
                with dispatch.exclusive_lease():
                    with lease.open("rb") as other:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
                lease.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "lock-custody"):
                    with dispatch.exclusive_lease():
                        self.fail("unsafe lease admitted")
                lease.unlink()
                lease.symlink_to(root / "missing")
                with self.assertRaises(OSError):
                    with dispatch.exclusive_lease():
                        self.fail("symlink lease admitted")

    def test_observe_holds_lock_and_never_authorizes_install(self):
        archive = b"fixture"
        digest = admission.sha(archive)
        now = dt.datetime.now(dt.timezone.utc)
        row = dict(self.row, archive_sha256=digest,
                   issued_at=(now - dt.timedelta(minutes=1)).isoformat(),
                   expires_at=(now + dt.timedelta(hours=1)).isoformat())
        raw = json.dumps(row).encode()
        info = SimpleNamespace(st_mode=0o100600, st_uid=0, st_gid=0, st_nlink=1)
        with patch.object(admission, "require_identity", return_value=self.machine), \
             patch.object(admission.outer, "LOCK", SimpleNamespace(lstat=lambda: info)), \
             patch.object(admission.outer, "operations_lock", return_value=nullcontext()) as lock, \
             patch.object(admission.host, "read_private", return_value=raw), \
             patch.object(admission.package, "verify_archive") as verify, \
             patch.object(admission, "collect_units", return_value={}) as units, \
             patch.object(admission, "collect_containers", return_value={}) as containers, \
             patch.object(admission, "collect_files", return_value={}) as files:
            result = admission.observe(repository=Path("."), source=self.source,
                                       archive=archive, digest=digest)
            lock.assert_called_once()
            verify.assert_called_once()
            for collector in (units, containers, files):
                self.assertEqual(collector.call_count, 2)
            for key in ("installation_authorized", "installation_performed",
                        "deployment_authorized", "activation_authorized"):
                self.assertIs(result[key], False)
            files.side_effect = [{}, {"drift": None}]
            with self.assertRaisesRegex(ValueError, "inventory-drift"):
                admission.observe(repository=Path("."), source=self.source,
                                  archive=archive, digest=digest)

    def test_observe_rejects_wrong_host_before_commands(self):
        with patch.object(admission, "require_identity", side_effect=ValueError("wrong-host")), \
             patch.object(admission.host, "command") as command:
            with self.assertRaisesRegex(ValueError, "wrong-host"):
                admission.observe(repository=Path("."), source=self.source,
                                  archive=b"fixture", digest=self.digest)
            command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
