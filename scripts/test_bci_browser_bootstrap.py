"""Execute the actual bootstrap shell against synthetic, non-networked Docker."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("timeout"),
                     "CI bootstrap shell requires Linux/POSIX tools")
class BrowserBootstrapTests(unittest.TestCase):
    def execute(self, *, ci=True, health=0, pull=0, hosted=True):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "bin").mkdir()
            shutil.copyfile(ROOT / "scripts/bootstrap.sh", root / "scripts/bootstrap.sh")
            (root / "scripts/install-fonts.sh").write_text("exit 0\n")
            (root / ".env").write_text("synthetic=true\n")
            docker = root / "bin/docker"
            docker.write_text("""#!/usr/bin/env bash
set -eu
printf '%s\\n' "$*" >> "$BCI_TEST_LOG"
case "$*" in
  'compose --profile tools pull cli') exit "$BCI_TEST_PULL" ;;
  'compose up -d --wait --wait-timeout 180 db wordpress') exit "$BCI_TEST_HEALTH" ;;
  *) exit 0 ;;
esac
""")
            docker.chmod(0o700)
            log = root / "docker.log"
            env = dict(os.environ, PATH=str(root / "bin") + os.pathsep + os.environ["PATH"],
                       GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted" if hosted else "self-hosted",
                       GITHUB_RUN_ID="42", GITHUB_JOB="browser_commerce",
                       COMPOSE_PROJECT_NAME="bci-42-browser_commerce",
                       GITHUB_STEP_SUMMARY=str(root / "summary"), BCI_TEST_LOG=str(log),
                       BCI_TEST_HEALTH=str(health), BCI_TEST_PULL=str(pull))
            args = ["bash", str(root / "scripts/bootstrap.sh")]
            if ci:
                args.append("--ci-isolated-browser")
            result = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                    text=True, timeout=10)
            return result, log.read_text() if log.exists() else ""

    def test_ci_prefetch_and_health_join_before_cli(self):
        result, log = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("compose --profile tools pull cli", log)
        self.assertIn("compose up -d --wait --wait-timeout 180 db wordpress", log)
        self.assertIn("compose run --rm -T --no-deps cli", log)
        self.assertLess(log.index("pull cli"), log.index("compose run"))
        self.assertLess(log.index("--wait-timeout"), log.index("compose run"))

    def test_health_failure_blocks_cli_even_if_prefetch_succeeds(self):
        result, log = self.execute(health=7)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("compose run", log)

    def test_prefetch_failure_keeps_normal_pinned_cli_run(self):
        result, log = self.execute(pull=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cli_prefetch_exit=8", result.stdout)
        self.assertIn("compose run --rm -T --no-deps cli", log)

    def test_local_mode_unchanged_and_non_hosted_ci_rejected(self):
        result, log = self.execute(ci=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("pull cli", log)
        self.assertIn("compose run --rm -T cli", log)
        result, log = self.execute(hosted=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(log, "")

    def test_locked_npm_install_precedes_chromium_and_scopes_skip_flag(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            (root / "bin").mkdir()
            shutil.copyfile(ROOT / "scripts/bci-browser-runtime.sh",
                            root / "scripts/bci-browser-runtime.sh")
            (root / "scripts/bci-chromium-runtime.sh").write_text(
                'test -z "${PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD:-}" || exit 9\n'
                'printf "chromium:%s\\n" "$1" >> "$BCI_TEST_LOG"\n')
            for command in ("python3", "npm", "git"):
                script = root / "bin" / command
                script.write_text(
                    '#!/usr/bin/env bash\n'
                    'printf "%s:%s\\n" "${0##*/}" "${PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD:-unset}" >> "$BCI_TEST_LOG"\n'
                    'if [[ "${0##*/}" == npm ]]; then exit "$BCI_TEST_NPM"; fi\n')
                script.chmod(0o700)
            log = root / "runtime.log"
            env = dict(os.environ, PATH=str(root / "bin") + os.pathsep + os.environ["PATH"],
                       BCI_TEST_LOG=str(log), BCI_TEST_NPM="0",
                       GITHUB_STEP_SUMMARY=str(root / "summary"))
            env.pop("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", None)
            args = ["bash", "scripts/bci-browser-runtime.sh", "true"]
            result = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(log.read_text().splitlines(),
                             ["python3:unset", "npm:1", "git:unset", "chromium:true"])
            log.unlink()
            env["BCI_TEST_NPM"] = "4"
            result = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 4)
            self.assertEqual(log.read_text().splitlines(), ["python3:unset", "npm:1"])
