import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bab_aggregate_refresh.ps1"


def ps_text():
    return SCRIPT.read_text(encoding="utf-8")


class RefreshScriptContractTests(unittest.TestCase):
    def test_single_instance_log_and_publisher_contract(self):
        text = ps_text()
        # Single-instance guard: named mutex; overlap exits 75 without publishing.
        self.assertIn("[string]$MutexName = 'BakataBabAggregateRefresh'", text)
        self.assertIn("System.Threading.Mutex", text)
        self.assertIn("WaitOne(0)", text)
        self.assertIn("AbandonedMutexException", text)
        self.assertIn("$AlreadyRunningExitCode = 75", text)
        self.assertIn("skipped-already-running", text)
        # Existing publisher, repo root from the script path, no new credentials.
        self.assertIn("Split-Path -Parent $PSScriptRoot", text)
        self.assertIn("'scripts\\publish_bab_aggregate.py'", text)
        self.assertIn("'--publish', '--profile', 'bakata'", text)
        self.assertNotIn("AKIA", text)
        self.assertNotIn("aws_secret", text.lower())
        self.assertNotIn("secret_key", text.lower())
        # One sanitized JSON log line per run at the documented local path.
        self.assertIn("Temp\\opencode\\bab-aggregate-refresh.log", text)
        self.assertIn("published_version", text)
        self.assertIn("ConvertTo-Json -Compress", text)
        # Operator registration: every 10 min, interactive /IT, no overlap.
        self.assertIn("schtasks /Create", text)
        self.assertIn("/SC MINUTE /MO 10 /IT", text)
        self.assertIn("BakataBabAggregateRefresh", text)
        # Simulated mode never publishes: DryRun omits --publish.
        self.assertIn("[switch]$DryRun", text)
        self.assertIn("if (-not $DryRun)", text)


class RefreshGuardIntegrationTests(unittest.TestCase):
    """Windows/pwsh only, -DryRun only: no AWS is ever called."""

    def setUp(self):
        if os.name != "nt":
            self.skipTest("PowerShell mutex guard is Windows-only")
        self.pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if not self.pwsh:
            self.skipTest("pwsh/powershell not available")
        self.mutex_name = f"BakataBabAggregateRefreshTest-{os.getpid()}"

    def run_refresh(self, log_path):
        return subprocess.run(
            [self.pwsh, "-NoProfile", "-NonInteractive", "-File", str(SCRIPT),
             "-DryRun", "-LogPath", str(log_path), "-Python", sys.executable,
             "-MutexName", self.mutex_name],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120)

    def test_overlap_exits_75_and_sequential_runs_do_not(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            log_path = folder / "bab-aggregate-refresh.log"
            ready = folder / "holder-ready.txt"
            holder_cmd = (
                f"$m=New-Object System.Threading.Mutex($false,'{self.mutex_name}');"
                "$null=$m.WaitOne(0);"
                "Set-Content -LiteralPath $env:BAB_TEST_READY -Value 1;"
                "Start-Sleep -Seconds 60"
            )
            env = dict(os.environ, BAB_TEST_READY=str(ready))
            holder = subprocess.Popen(
                [self.pwsh, "-NoProfile", "-NonInteractive", "-Command", holder_cmd],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    if ready.exists():
                        break
                    time.sleep(0.1)
                self.assertTrue(ready.exists(), "mutex holder did not start")
                blocked = self.run_refresh(log_path)
                self.assertEqual(blocked.returncode, 75, blocked.stdout + blocked.stderr)
            finally:
                holder.terminate()
                try:
                    holder.wait(timeout=10)
                except subprocess.SubprocessError:
                    holder.kill()
            lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
            self.assertEqual(len(lines), 1, lines)
            skipped = json.loads(lines[0])
            self.assertEqual(skipped["exit"], 75)
            self.assertEqual(skipped["state"], "skipped-already-running")
            self.assertIsNone(skipped["published_version"])
            # Two consecutive DryRun runs: no overlap (never 75), one log line
            # each, publisher exit passthrough (0 validated locally, or 2 when
            # the local bus is unavailable in this environment).
            for expected in (2, 3):
                run = self.run_refresh(log_path)
                self.assertIn(run.returncode, (0, 2), run.stdout + run.stderr)
                lines = log_path.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), expected, lines)
                entry = json.loads(lines[-1])
                self.assertIn("timestamp", entry)
                self.assertEqual(entry["exit"], run.returncode)
                self.assertEqual(entry["mode"], "dry-run")
                self.assertIn(entry["state"],
                              ("validated", "blocked-or-reconciliation-required", None))
                self.assertNotIn("content", json.dumps(entry).lower())


if __name__ == "__main__":
    unittest.main()
