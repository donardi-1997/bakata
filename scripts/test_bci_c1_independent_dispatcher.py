"""Independent dispatcher contract; all process/lock fixtures use temporary paths."""
import hashlib
import importlib.util
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infra/c1-package-guard/dispatch.py"
PREFIX = "/usr/bin/python3 -I -B /usr/local/lib/bakata-c1-package-guard/dispatch.py"

if os.name == "posix":
    spec = importlib.util.spec_from_file_location("dispatcher", SOURCE)
    dispatcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dispatcher)


class LayoutTests(unittest.TestCase):
    def test_routes_outside_mutable_archive(self):
        folder = ROOT / "infra/c1-package-guard/dispatcher-systemd"
        expected = {
            "bakata-prod-runtime.service": ("boot", "stop"),
            "bakata-wordpress-upstream-prepare.service": ("upstream", None),
            "bakata-scheduler-runner.service": ("scheduler", None),
        }
        paths = {p for p in folder.rglob("*.conf")}
        self.assertEqual(paths, {folder / (name + ".d") /
                                 "91-c1-package-dispatch.conf" for name in expected})
        destinations = {p for p, _ in package.sources().values()}
        for name, (start, stop) in expected.items():
            suffix = name + ".d/91-c1-package-dispatch.conf"
            raw = "[Service]\nExecStart=\nExecStart=" + PREFIX + " " + start + "\n"
            if stop:
                raw += "ExecStop=\nExecStop=" + PREFIX + " " + stop + "\n"
            self.assertEqual((folder / suffix).read_text(), raw)
            self.assertNotIn("/etc/systemd/system/" + suffix, destinations)
        self.assertNotIn(str(SOURCE.relative_to(ROOT)), package.sources())


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux flock/exec fixture")
class DispatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="c1-dispatch-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = self.root / dispatcher.LEASE
        self.lock.touch(mode=0o600)
        for target, value in (("STATE", self.root), ("ancestors", lambda p: None),
                              ("directory", lambda *a, **k: None),
                              ("same_file", lambda fd, *a: os.fstat(fd))):
            p = patch.object(dispatcher, target, value)
            p.start()
            self.addCleanup(p.stop)
        # Metadata only is substituted here. Real root custody is covered
        # by the native VM proof; flock and exec are real in this fixture.
        for name in ("geteuid", "getegid"):
            p = patch.object(dispatcher.os, name, return_value=0)
            p.start()
            self.addCleanup(p.stop)

    def test_fixed_allowlist_and_argv(self):
        for op in ("boot", "stop", "upstream", "scheduler"):
            self.assertEqual(dispatcher.command([op])[0], op)
            with self.assertRaises(ValueError):
                dispatcher.command([op, "--base", "/tmp"])
        _, argv = dispatcher.command(["release", "a" * 40, "b" * 64])
        self.assertEqual(argv[-4:], ("--sha", "a" * 40, "--correlation-id", "b" * 64))
        for args in ([], ["shell"], ["release", "main", "b" * 64],
                     ["release", "a" * 40, "b" * 64, "--base", "/tmp"]):
            with self.assertRaises(ValueError):
                dispatcher.command(args)

    def test_guard_digest(self):
        self.assertEqual(hashlib.sha256((SOURCE.parent / "check.py").read_bytes()).hexdigest(),
                         dispatcher.CHECKER_SHA256)

    def test_shared_leases_coexist_exclusive_denied(self):
        with dispatcher.package_lease(exclusive=False):
            with dispatcher.package_lease(exclusive=False):
                with self.assertRaisesRegex(ValueError, "lease-busy"):
                    with dispatcher.package_lease(exclusive=True):
                        self.fail("exclusive entered")
        with dispatcher.package_lease(exclusive=True):
            with self.assertRaisesRegex(ValueError, "lease-busy"):
                with dispatcher.package_lease(exclusive=False):
                    self.fail("shared entered")

    def test_missing_lease_never_created(self):
        self.lock.unlink()
        with self.assertRaises(FileNotFoundError):
            with dispatcher.package_lease(exclusive=False):
                self.fail("missing lease accepted")
        self.assertFalse(self.lock.exists())

    def test_all_operations_including_stop_refuse_pending(self):
        with patch.object(dispatcher, "check_clear", side_effect=ValueError("pending")), \
                patch.object(dispatcher.os, "execve") as execute:
            for args in (["boot"], ["stop"], ["scheduler"], ["upstream"],
                         ["release", "a" * 40, "b" * 64]):
                with self.assertRaisesRegex(ValueError, "pending"):
                    dispatcher.dispatch(args)
            execute.assert_not_called()

    def test_real_exec_keeps_shared_lease_until_abrupt_exit(self):
        payload = self.root / "old.py"
        payload.write_text("import sys\nprint('ready', flush=True)\nsys.stdin.read()\n")
        launcher = """
import importlib.util, os, sys
from pathlib import Path
from unittest.mock import patch
spec = importlib.util.spec_from_file_location('dispatcher', sys.argv[1])
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
d.STATE = Path(sys.argv[2])
d.PYTHON = sys.executable
d.TARGETS = {'boot': Path(sys.argv[3])}
d.ancestors = lambda p: None
d.directory = lambda *a, **k: None
d.same_file = lambda fd, *a: os.fstat(fd)
d.check_clear = lambda: None
with patch.object(d.os, 'geteuid', return_value=0), patch.object(d.os, 'getegid', return_value=0):
    d.dispatch(['boot'])
"""
        child = subprocess.Popen([sys.executable, "-c", launcher, str(SOURCE),
                                  str(self.root), str(payload)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            ready, _, _ = select.select([child.stdout], [], [], 10)
            self.assertTrue(ready, "payload did not reach exec")
            self.assertEqual(child.stdout.readline(), b"ready\n")
            with dispatcher.package_lease(exclusive=False):
                with self.assertRaisesRegex(ValueError, "lease-busy"):
                    with dispatcher.package_lease(exclusive=True):
                        self.fail("writer overlapped old payload")
            child.kill()
            child.wait(timeout=10)
            with dispatcher.package_lease(exclusive=True):
                pass
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            for stream in (child.stdin, child.stdout, child.stderr):
                stream.close()


if __name__ == "__main__":
    unittest.main()
