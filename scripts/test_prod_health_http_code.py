#!/usr/bin/env python3
"""bakata-prod-health must never emit a leading-zero http_code (invalid JSON)."""
from pathlib import Path
import shutil
import subprocess
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "infra/prod4gb/bakata-prod-health"


def _normalisation_lines():
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines)
                 if line.startswith('case "$wp_code" in [1-5]'))
    return lines[start:start + 2]


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class HttpCodeNormalisation(unittest.TestCase):
    def run_case(self, code):
        script = ('wp_code="%s"\n' % code
                  + "\n".join(_normalisation_lines())
                  + '\nprintf "%s %s" "$wp_code" "$wp_state"\n')
        return subprocess.run(["sh", "-c", script], capture_output=True,
                              text=True, check=True).stdout

    def test_connection_failure_000_becomes_json_null_and_unknown(self):
        self.assertEqual(self.run_case("000"), "null unknown")

    def test_real_codes_are_kept_and_classified(self):
        self.assertEqual(self.run_case("200"), "200 healthy")
        self.assertEqual(self.run_case("404"), "404 healthy")
        self.assertEqual(self.run_case("503"), "503 unhealthy")

    def test_existing_null_stays_null(self):
        self.assertEqual(self.run_case("null"), "null unknown")


if __name__ == "__main__":
    unittest.main()
