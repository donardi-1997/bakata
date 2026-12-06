from pathlib import Path
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


class ProductionReleaseLatchTests(unittest.TestCase):
    def test_rc3_treats_even_a_dangling_marker_symlink_as_blocking(self):
        script = source("scripts/deploy-production-rc3.sh")
        guard = '[[ ! -e "$state/in-progress" && ! -L "$state/in-progress" ]]'
        self.assertEqual(script.count(guard), 2)

    def test_backup_checks_latch_after_lock_before_snapshot_or_docker(self):
        script = source("scripts/backup-dev.sh")
        lock = script.index("flock -w 120 9")
        marker = script.index('[[ ! -e "$release_marker" && ! -L "$release_marker" ]]')
        directory = script.index('install -d -o root -g root -m 700 "$base"')
        snapshot = script.index("/usr/local/sbin/bakata-consistent-compose-snapshot")
        self.assertLess(lock, marker)
        self.assertLess(marker, directory)
        self.assertLess(marker, snapshot)

    def test_snapshot_helper_checks_latch_before_any_docker_call(self):
        script = source("scripts/consistent-compose-snapshot.sh")
        lock = script.index("flock -n 9")
        qa_context = script.index("Unrecognized BQI QA snapshot context.")
        marker = script.index('[[ ! -e "$release_marker" && ! -L "$release_marker" ]]')
        docker = script.index("docker compose")
        self.assertIn('[[ $lock_target == "$lock_path" ]]', script)
        self.assertLess(qa_context, marker)
        self.assertLess(lock, marker)
        self.assertLess(marker, docker)

    def test_backup_and_preflight_callers_never_clear_the_marker(self):
        for path in (
            "scripts/backup-dev.sh",
            "scripts/consistent-compose-snapshot.sh",
            "scripts/dropify-dev-preflight.py",
        ):
            with self.subTest(path=path):
                text = source(path)
                self.assertNotIn('rm -f "$release_marker"', text)
                self.assertNotIn('rm -f "$state/in-progress"', text)
                self.assertNotIn('unlink(PRODUCTION_RELEASE_MARKER)', text)

    def test_rc3_renames_marker_only_after_verified_terminal_smoke(self):
        script = source("scripts/deploy-production-rc3.sh")
        rollback_smoke = script.index('if g diff --quiet && g diff --cached --quiet')
        rollback_rename = script.index('mv -- "$state/in-progress" "$state/rolled-back-$stamp"')
        success_smoke = script.index('smoke "$target"')
        success_rename = script.index('mv -- "$state/in-progress" "$state/succeeded-$stamp"')
        self.assertLess(rollback_smoke, rollback_rename)
        self.assertLess(success_smoke, success_rename)

    def test_dropify_checks_latch_inside_lock_before_live_query(self):
        script = source("scripts/dropify-dev-preflight.py")
        lock = script.index("fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)")
        marker = script.index("if production_release_pending():")
        docker = script.index('["docker","compose","exec"')
        self.assertLess(lock, marker)
        self.assertLess(marker, docker)

    @unittest.skipUnless(os.name == "posix", "Dropify preflight requires fcntl")
    def test_dropify_marker_helper_fails_closed_for_present_entries(self):
        path = ROOT / "scripts" / "dropify-dev-preflight.py"
        spec = importlib.util.spec_from_file_location("dropify_preflight_latch", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            marker = state / "in-progress"
            self.assertFalse(module.production_release_pending(marker))
            state.mkdir()
            marker.write_text("pending\n", encoding="utf-8")
            self.assertTrue(module.production_release_pending(marker))
            marker.unlink()
            marker.symlink_to(state / "missing")
            self.assertTrue(module.production_release_pending(marker))

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash") and shutil.which("flock"),
        "requires Linux shell and flock",
    )
    def test_snapshot_marker_blocks_docker_until_reconciled(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "state" / "in-progress"
            marker.parent.mkdir()
            lock = root / "operation.lock"
            output = root / "snapshot"
            output.mkdir()
            stub = root / "stub"
            stub.mkdir()
            docker_called = root / "docker-called"
            docker = stub / "docker"
            docker.write_text(
                "#!/bin/sh\nprintf called > \"$DOCKER_CALLED\"\nexit 99\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            script_text = source("scripts/consistent-compose-snapshot.sh")
            script_text = script_text.replace(
                "/var/lib/bakata-production-release/in-progress", str(marker)
            ).replace("/run/lock/bakata-deploy.lock", str(lock))
            script = root / "snapshot.sh"
            script.write_text(script_text, encoding="utf-8", newline="\n")
            env = os.environ.copy()
            env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
            env["DOCKER_CALLED"] = str(docker_called)
            env.pop("BTH_FIXTURE", None)
            env.pop("COMPOSE_PROJECT_NAME", None)

            marker.write_text("previous\ntarget\nbackup\n", encoding="utf-8")
            blocked = subprocess.run(
                ["bash", str(script), str(output)],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(blocked.returncode, 78, blocked.stderr)
            self.assertFalse(docker_called.exists())

            marker.unlink()
            spoofed_qa = env.copy()
            spoofed_qa["COMPOSE_PROJECT_NAME"] = "bakata-bqi-qa"
            rejected_context = subprocess.run(
                ["bash", str(script), str(output)],
                env=spoofed_qa, capture_output=True, text=True, check=False,
            )
            self.assertEqual(rejected_context.returncode, 78, rejected_context.stderr)
            self.assertFalse(docker_called.exists())

            allowed_to_reach_docker = subprocess.run(
                ["bash", str(script), str(output)],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(allowed_to_reach_docker.returncode, 1)
            self.assertTrue(docker_called.is_file())


if __name__ == "__main__":
    unittest.main()
