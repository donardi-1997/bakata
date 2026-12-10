import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import dev_slot


class SlotManagerTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "slots"

    def tearDown(self):
        self.temporary.cleanup()

    def manager(self, slots=2, **kwargs):
        options = {"root": self.root, "slots": slots, "owner": "test-owner",
                   "ttl": 60, "poll": 0.01}
        options.update(kwargs)
        return dev_slot.SlotManager(**options)

    def test_acquire_creates_a_lease_and_release_removes_it(self):
        manager = self.manager()
        lease = manager.acquire(command="unit")
        path = self.root / f"slot-{lease['slot']}.lock"
        self.assertTrue(path.exists())
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["owner"], "test-owner")
        self.assertEqual(payload["command"], "unit")
        self.assertTrue(manager.release())
        self.assertFalse(path.exists())
        self.assertFalse(manager.release())

    def test_slot_count_is_enforced(self):
        first = self.manager(slots=1)
        first.acquire()
        second = self.manager(slots=1)
        with self.assertRaises(dev_slot.SlotTimeout):
            second.acquire(timeout=0.05)
        first.release()

    def test_stale_lease_is_reclaimed_by_age(self):
        old = self.manager(slots=1, ttl=0.01)
        old.acquire()
        time.sleep(0.03)
        new = self.manager(slots=1, ttl=0.01)
        lease = new.acquire(timeout=0.2)
        self.assertEqual(lease["slot"], 0)
        new.release()

    def test_dead_pid_lease_is_reclaimed(self):
        path = self.root / "slot-0.lock"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"pid": -1, "owner": "gone"}), encoding="utf-8")
        manager = self.manager(slots=1)
        lease = manager.acquire(timeout=0.2)
        self.assertEqual(lease["slot"], 0)
        manager.release()

    def test_live_lease_is_not_stolen(self):
        path = self.root / "slot-0.lock"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"pid": os.getpid(), "owner": "live"}), encoding="utf-8")
        manager = self.manager(slots=1)
        with self.assertRaises(dev_slot.SlotTimeout):
            manager.acquire(timeout=0.05)

    def test_release_never_removes_a_foreign_token(self):
        manager = self.manager()
        lease = manager.acquire()
        path = self.root / f"slot-{lease['slot']}.lock"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["token"] = "someone-else"
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertFalse(manager.release())
        self.assertTrue(path.exists())
        path.unlink()

    def test_status_reports_leases_and_free_slots(self):
        manager = self.manager(slots=2)
        self.assertTrue(all(lease["lease"] is None for lease in manager.status()["leases"]))
        lease = manager.acquire()
        status = manager.status()
        self.assertEqual(status["slots"], 2)
        held = [item for item in status["leases"] if item["lease"]]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["lease"]["owner"], "test-owner")
        self.assertFalse(held[0]["stale"])
        manager.release()

    def test_environment_override_controls_slot_count(self):
        with mock.patch.dict(os.environ, {dev_slot.common.SLOTS_ENV: "3"}):
            self.assertEqual(self.manager(slots=None).slots, 3)

    def test_context_manager_releases_on_exit(self):
        manager = self.manager(slots=1)
        with manager:
            self.assertTrue((self.root / "slot-0.lock").exists())
        self.assertFalse((self.root / "slot-0.lock").exists())

    def test_terminated_owner_process_is_reclaimed(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        path = self.root / "slot-0.lock"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"pid": child.pid, "owner": "terminated"}), encoding="utf-8")
        child.terminate()
        child.wait(timeout=20)
        manager = self.manager(slots=1)
        lease = manager.acquire(timeout=0.5)
        self.assertEqual(lease["slot"], 0)
        manager.release()

    def test_run_in_slot_releases_on_interrupt(self):
        manager = self.manager(slots=1)
        with mock.patch.object(dev_slot, "SlotManager", return_value=manager), \
                mock.patch.object(dev_slot.subprocess, "Popen") as popen, \
                mock.patch.object(dev_slot.signal, "signal", return_value=None):
            process = popen.return_value
            process.poll.return_value = None
            process.wait.side_effect = [KeyboardInterrupt(), 0]
            with self.assertRaises(KeyboardInterrupt):
                dev_slot.run_in_slot(["fake-command"])
        self.assertFalse((self.root / "slot-0.lock").exists())

    def test_run_in_slot_executes_a_real_command_and_releases(self):
        with mock.patch.dict(os.environ, {dev_slot.common.LOCK_ENV: str(self.root)}):
            code = dev_slot.run_in_slot(
                [sys.executable, "-c", "raise SystemExit(0)"], slots=1)
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "slot-0.lock").exists())

    def test_pid_liveness(self):
        self.assertTrue(dev_slot.pid_alive(os.getpid()))
        self.assertFalse(dev_slot.pid_alive(-1))
        self.assertFalse(dev_slot.pid_alive(None))


CLI = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "dev_slot.py")]


class SlotCliTest(unittest.TestCase):
    """Exercise the real CLI, not just SlotManager internals."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "slots"
        self.children = []
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self._terminate_children)

    def _terminate_children(self):
        for process in self.children:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def _environment(self):
        environment = dict(os.environ)
        environment[dev_slot.common.LOCK_ENV] = str(self.root)
        return environment

    def cli(self, *args, timeout=90):
        return subprocess.run(
            CLI + [str(arg) for arg in args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=self._environment(),
        )

    def start(self, *args):
        process = subprocess.Popen(
            CLI + [str(arg) for arg in args], stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=self._environment(),
        )
        self.children.append(process)
        return process

    def wait_for_slot(self, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if (self.root / "slot-0.lock").exists():
                return
            time.sleep(0.05)
        self.fail("slot lease was not created")

    def test_cli_run_executes_and_releases(self):
        result = self.cli("--slots", 1, "run", "--", sys.executable, "-c", "print('cli-ok')")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cli-ok", result.stdout)
        self.assertNotIn("unexpected keyword argument", result.stderr)
        self.assertEqual(list(self.root.glob("slot-*.lock")), [])

    def test_cli_run_propagates_child_exit_code(self):
        result = self.cli("--slots", 1, "run", "--", sys.executable, "-c",
                          "raise SystemExit(7)")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(list(self.root.glob("slot-*.lock")), [])

    def test_cli_status_reports_owner_and_recovers_after_termination(self):
        holder = self.start("--slots", 1, "--owner", "cli-holder", "run", "--",
                            sys.executable, "-c", "import time; time.sleep(5)")
        self.wait_for_slot()
        status = self.cli("--slots", 1, "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        owners = [lease["lease"]["owner"] for lease in json.loads(status.stdout)["leases"]
                  if lease["lease"]]
        self.assertEqual(owners, ["cli-holder"])
        holder.terminate()
        holder.wait(timeout=15)
        second = self.cli("--slots", 1, "run", "--timeout", 10, "--",
                          sys.executable, "-c", "print('recovered')")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("recovered", second.stdout)

    def test_cli_timeout_when_the_only_slot_is_busy(self):
        holder = self.start("--slots", 1, "run", "--", sys.executable, "-c",
                            "import time; time.sleep(5)")
        self.wait_for_slot()
        blocked = self.cli("--slots", 1, "run", "--timeout", 0.3, "--",
                           sys.executable, "-c", "pass")
        self.assertEqual(blocked.returncode, 75)
        holder.terminate()
        holder.wait(timeout=15)

    def test_cli_prune_removes_a_stale_lease(self):
        self.root.mkdir(parents=True)
        path = self.root / "slot-0.lock"
        path.write_text(json.dumps({"pid": -1, "owner": "gone"}), encoding="utf-8")
        old = time.time() - 7200
        os.utime(path, (old, old))
        result = self.cli("--slots", 1, "prune")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
