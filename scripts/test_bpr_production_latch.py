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
        self.assertEqual(script.count("flock -n 9"), 1)
        self.assertNotIn("RUNNER_TEMP", script)
        self.assertNotIn("GITHUB_ACTIONS", script)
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

    def test_rc3_fsyncs_release_state_and_marker_before_stopping_wordpress(self):
        script = source("scripts/deploy-production-rc3.sh")
        state_sync = script.index('durable_sync "d:$state" d:/var/lib')
        marker_write = script.index(
            "printf '%s\\n' \"$previous\" \"$target\" \"$backup\" > \"$state/in-progress\""
        )
        marker_sync = script.index('durable_sync "f:$state/in-progress" "d:$state"')
        stop = script.index('docker compose stop --timeout 30 wordpress >/dev/null 2>&1')
        self.assertLess(state_sync, marker_write)
        self.assertLess(marker_write, marker_sync)
        self.assertLess(marker_sync, stop)

    def test_dropi_overlay_deployer_is_locked_wordpress_only_and_has_base_rollback(self):
        script = source("scripts/deploy-production-dropi-overlay.sh")
        self.assertIn(
            'docker compose -f "$repo/compose.yaml" -f "$repo/$overlay" \\\n'
            '    --project-name bakata "$@"',
            script,
        )
        self.assertIn("flock -n 9", script)
        self.assertIn("g merge-base --is-ancestor HEAD origin/main", script)
        self.assertIn("base_dc up -d --no-deps --force-recreate", script)
        self.assertIn("dc up -d --no-deps --force-recreate", script)
        self.assertIn("mariadb_container_id", script)
        self.assertIn("os.fsync(snapshot_fd)", script)
        self.assertIn("finish_marker", script)
        self.assertIn("PRODUCTION_DROPI_OVERLAY_ROLLBACK_UNCERTAIN", script)
        self.assertNotIn("docker compose down", script)
        self.assertNotIn("--remove-orphans", script)

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "requires Linux shell and flock",
    )
    def test_rc3_durable_sync_fsyncs_files_and_directories(self):
        script = source("scripts/deploy-production-rc3.sh")
        start = script.index("durable_sync() {")
        end = script.index("\n}\n", start) + 2
        function = script[start:end]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "in-progress"
            marker.write_text("previous\ntarget\nbackup\n", encoding="utf-8")
            subprocess.run(
                ["bash", "-c", function + f'\ndurable_sync "f:{marker}" "d:{root}"'],
                check=True, capture_output=True, text=True,
            )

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

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash"),
        "requires Linux shell and flock",
    )
    def test_fixture_environment_flags_cannot_change_the_host_lock(self):
        import fcntl

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker_root = root / "state"
            marker_root.mkdir()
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
                "/var/lib/bakata-production-release/in-progress",
                str(marker_root / "in-progress"),
            ).replace("/run/lock/bakata-deploy.lock", str(lock))
            script = root / "snapshot.sh"
            script.write_text(script_text, encoding="utf-8", newline="\n")
            fixtures = (
                (
                    "BTH hosted fixture",
                    "operation.lock",
                    {
                        "BTH_FIXTURE": "1",
                        "COMPOSE_PROJECT_NAME": "bth-12345-1-src",
                    },
                    True,
                ),
                (
                    "restore hosted fixture",
                    "operation.lock",
                    {
                        "BAKATA_BACKUP_RESTORE_DRILL": "1",
                        "COMPOSE_PROJECT_NAME": "bakata-drill-src-20261206000000-99",
                    },
                    True,
                ),
                (
                    "BTH fixture flags outside hosted runner",
                    "operation.lock",
                    {
                        "BTH_FIXTURE": "1",
                        "COMPOSE_PROJECT_NAME": "bth-12345-1-src",
                    },
                    False,
                ),
                (
                    "restore fixture flags outside hosted runner",
                    "operation.lock",
                    {
                        "BAKATA_BACKUP_RESTORE_DRILL": "1",
                        "COMPOSE_PROJECT_NAME": "bakata-drill-src-20261206000000-99",
                    },
                    False,
                ),
            )
            for label, filename, extra, github_fixture in fixtures:
                with self.subTest(fixture=label):
                    env = os.environ.copy()
                    env.update({
                        "PATH": str(stub) + os.pathsep + env.get("PATH", ""),
                        "DOCKER_CALLED": str(docker_called),
                    })
                    if github_fixture:
                        env.update({
                            "GITHUB_ACTIONS": "true",
                            "RUNNER_ENVIRONMENT": "github-hosted",
                            "RUNNER_TEMP": str(root),
                            "GITHUB_RUN_ID": "12345",
                            "GITHUB_RUN_ATTEMPT": "1",
                        })
                    else:
                        for variable in (
                            "GITHUB_ACTIONS",
                            "RUNNER_ENVIRONMENT",
                            "RUNNER_TEMP",
                            "GITHUB_RUN_ID",
                            "GITHUB_RUN_ATTEMPT",
                        ):
                            env.pop(variable, None)
                    env.update(extra)
                    fixture_lock = root / filename
                    descriptor = os.open(fixture_lock, os.O_CREAT | os.O_RDWR, 0o600)
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        result = subprocess.run(
                            ["bash", str(script), str(output)],
                            env=env, capture_output=True, text=True, check=False,
                        )
                    finally:
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                        os.close(descriptor)
                    self.assertEqual(result.returncode, 75, result.stderr)
                    self.assertFalse(docker_called.exists())

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires Bash")
    def test_restore_drill_rejects_remote_docker_before_compose(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stub = root / "stub"
            stub.mkdir()
            docker_log = root / "docker.log"
            docker = stub / "docker"
            docker.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >> \"$DOCKER_LOG\"\n"
                "case \"$1 $2\" in\n"
                "  'context show') printf 'default\\n' ;;\n"
                "  'context inspect') printf '%s\\n' \"$DOCKER_STUB_ENDPOINT\" ;;\n"
                "  *) exit 97 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            script = root / "test-backup-restore.sh"
            script.write_text(
                source("scripts/test-backup-restore.sh"),
                encoding="utf-8",
                newline="\n",
            )
            env = os.environ.copy()
            env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
            env["DOCKER_LOG"] = str(docker_log)
            env["DOCKER_STUB_ENDPOINT"] = "ssh://production.example"
            env["BAKATA_BACKUP_RESTORE_DRILL"] = "1"
            env.pop("DOCKER_HOST", None)
            env.pop("DOCKER_CONTEXT", None)
            remote_context = subprocess.run(
                ["bash", str(script)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(remote_context.returncode, 78, remote_context.stderr)
            self.assertIn("requires a local Docker endpoint", remote_context.stderr)
            self.assertEqual(
                docker_log.read_text(encoding="utf-8").splitlines(),
                [
                    "context show",
                    "context inspect --format {{.Endpoints.docker.Host}} default",
                ],
            )

            docker_log.unlink()
            env["DOCKER_STUB_ENDPOINT"] = "npipe:////./pipe/docker_engine"
            windows_pipe = subprocess.run(
                ["bash", str(script)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(windows_pipe.returncode, 78, windows_pipe.stderr)
            self.assertIn("requires a local Docker endpoint", windows_pipe.stderr)
            self.assertEqual(
                docker_log.read_text(encoding="utf-8").splitlines(),
                [
                    "context show",
                    "context inspect --format {{.Endpoints.docker.Host}} default",
                ],
            )

            docker_log.unlink()
            env["DOCKER_HOST"] = "tcp://production.example:2376"
            overridden_endpoint = subprocess.run(
                ["bash", str(script)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(overridden_endpoint.returncode, 78)
            self.assertIn("refuses Docker endpoint overrides", overridden_endpoint.stderr)
            self.assertFalse(docker_log.exists())

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "requires Bash")
    def test_restore_drill_refuses_msys_before_docker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stub = root / "stub"
            stub.mkdir()
            docker_called = root / "docker-called"
            docker = stub / "docker"
            docker.write_text(
                "#!/bin/sh\nprintf called > \"$DOCKER_CALLED\"\nexit 99\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            script_text = source("scripts/test-backup-restore.sh").replace(
                "${OSTYPE:-}", "${RESTORE_TEST_OSTYPE:-}"
            )
            script = root / "test-backup-restore.sh"
            script.write_text(script_text, encoding="utf-8", newline="\n")
            env = os.environ.copy()
            env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
            env["DOCKER_CALLED"] = str(docker_called)
            env["BAKATA_BACKUP_RESTORE_DRILL"] = "1"
            env["RESTORE_TEST_OSTYPE"] = "msys"
            env.pop("DOCKER_HOST", None)
            env.pop("DOCKER_CONTEXT", None)
            result = subprocess.run(
                ["bash", str(script)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 78, result.stderr)
            self.assertIn("requires Linux", result.stderr)
            self.assertFalse(docker_called.exists())

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash") and shutil.which("flock"),
        "requires Linux shell and flock",
    )
    def test_snapshot_accepts_the_inherited_locked_fd_from_wrappers(self):
        import fcntl

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker_root = root / "state"
            marker_root.mkdir()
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
                "/var/lib/bakata-production-release/in-progress",
                str(marker_root / "in-progress"),
            ).replace("/run/lock/bakata-deploy.lock", str(lock))
            script = root / "snapshot.sh"
            script.write_text(script_text, encoding="utf-8", newline="\n")
            env = os.environ.copy()
            env["PATH"] = str(stub) + os.pathsep + env.get("PATH", "")
            env["DOCKER_CALLED"] = str(docker_called)
            for variable in (
                "GITHUB_ACTIONS",
                "RUNNER_ENVIRONMENT",
                "RUNNER_TEMP",
                "GITHUB_RUN_ID",
                "GITHUB_RUN_ATTEMPT",
                "BTH_FIXTURE",
                "BAKATA_BACKUP_RESTORE_DRILL",
                "COMPOSE_PROJECT_NAME",
            ):
                env.pop(variable, None)

            descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                command = 'exec 9>&"$1"; exec bash "$2" "$3" 9>&9'
                result = subprocess.run(
                    [
                        "bash", "-c", command, "snapshot-lock-test",
                        str(descriptor), str(script), str(output),
                    ],
                    env=env,
                    pass_fds=(descriptor,),
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(docker_called.is_file())

if __name__ == "__main__":
    unittest.main()
