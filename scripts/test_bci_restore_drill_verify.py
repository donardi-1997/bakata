"""The real batched restore checks must fail on every individual WP-CLI error."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = ["core is-installed", "plugin is-active woocommerce",
            "plugin is-active bakata-core", "theme is-active bakata"]


@unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "POSIX shell required")
class RestoreStateTests(unittest.TestCase):
    def execute(self, failure=""):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / "calls"
            wp = root / "wp"
            wp.write_text(
                '#!/bin/sh\n'
                'printf "%s\\n" "$*" >> "$BCI_TEST_CALLS"\n'
                'if [ "$*" = "$BCI_TEST_FAILURE" ]; then exit 17; fi\n'
                'exit 0\n', encoding="utf-8")
            wp.chmod(0o700)
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                       BCI_TEST_CALLS=str(log), BCI_TEST_FAILURE=failure)
            result = subprocess.run(
                ["sh", "-eu", "-s"],
                input=(ROOT / "scripts/restore-drill-verify-state.sh").read_text(encoding="utf-8"),
                text=True, capture_output=True, env=env, timeout=10)
            return result, log.read_text(encoding="utf-8").splitlines()

    def test_success_runs_all_original_checks_in_order(self):
        result, calls = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, EXPECTED)

    def test_each_failed_check_blocks_restore_gate(self):
        for index, command in enumerate(EXPECTED):
            with self.subTest(command=command):
                result, calls = self.execute(command)
                self.assertEqual(result.returncode, 17, result.stderr)
                self.assertEqual(calls, EXPECTED[:index + 1])
