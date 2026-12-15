import contextlib
import datetime as dt
import gzip
import inspect
import io
import json
import os
import socket
import tarfile
import tempfile
import unittest
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import bakata_prod_release_executor as ex

NOW = dt.datetime(2026, 12, 9, 12, 30, tzinfo=dt.timezone.utc)
SHA = "a" * 40


class SmokeEndpointTests(unittest.TestCase):
    def test_real_http_redirect_is_not_followed_and_bad_targets_fail(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            location = "http://127.0.0.1/"
            status = 301
            def do_GET(self):
                requests.append(self.path)
                self.send_response(self.status)
                if self.location:
                    self.send_header("Location", self.location)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/wp-login.php"
            # Exact PROD redirect: drops the port. Following it reaches a
            # different service; the probe must make only one request.
            with self.assertRaisesRegex(ValueError, "smoke-redirect"):
                ex.default_smoke(url, fallback_url=None)
            self.assertEqual(requests, ["/wp-login.php"])
            Handler.location = url
            with self.assertRaisesRegex(ValueError, "smoke-redirect"):
                ex.default_smoke(url, fallback_url=None)
            for location in ("http://example.invalid/", "http://127.0.0.1:9/",
                             "http://user@127.0.0.1/", "/unexpected", ""):
                Handler.location = location
                with self.assertRaisesRegex(ValueError, "smoke-redirect"):
                    ex.default_smoke(url, fallback_url=None)
            Handler.status = 500
            with self.assertRaisesRegex(ValueError, "smoke-http"):
                ex.default_smoke(url, fallback_url=None)
            Handler.status = 204
            with self.assertRaisesRegex(ValueError, "smoke-http"):
                ex.default_smoke(url, fallback_url=None)
            Handler.status = 200
            ex.default_smoke(url, fallback_url=None)
            self.assertTrue(requests)
            self.assertEqual(set(requests), {"/wp-login.php"})
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_default_targets_are_https_login_then_loopback_login(self):
        parameters = inspect.signature(ex.default_smoke).parameters
        self.assertEqual(parameters["url"].default,
                         "https://bakata.store/wp-login.php")
        self.assertEqual(parameters["fallback_url"].default,
                         "http://127.0.0.1:8080/wp-login.php")

    def test_network_exception_still_fails(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with self.assertRaises(urllib.error.URLError):
            ex.default_smoke(f"http://127.0.0.1:{port}/wp-login.php",
                             fallback_url=None)

    def test_fallback_only_on_name_resolution_and_direct_200(self):
        class FakeResponse:
            code = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def dns_error():
            return urllib.error.URLError(socket.gaierror(-2, "name-resolution-failed"))

        def http_error(code):
            return urllib.error.HTTPError("https://bakata.store/wp-login.php", code,
                                          "status", {}, io.BytesIO(b""))

        def attempt(outcomes, **kwargs):
            calls = []
            class FakeOpener:
                def open(self, req, timeout=None):
                    calls.append((req, timeout))
                    outcome = outcomes.pop(0)
                    if isinstance(outcome, BaseException):
                        raise outcome
                    return outcome
            caught = None
            with patch("urllib.request.build_opener", return_value=FakeOpener()):
                try:
                    ex.default_smoke(**kwargs)
                except Exception as exc:
                    caught = exc
            return calls, caught

        # Unresolvable public name: loopback login answers a direct 200.
        calls, caught = attempt([dns_error(), FakeResponse()])
        self.assertIsNone(caught)
        self.assertEqual([req.full_url for req, _ in calls],
                         ["https://bakata.store/wp-login.php",
                          "http://127.0.0.1:8080/wp-login.php"])
        self.assertEqual([timeout for _, timeout in calls], [5, 5])
        self.assertEqual([req.get_method() for req, _ in calls], ["GET", "GET"])
        self.assertEqual([req.data for req, _ in calls], [None, None])
        self.assertNotIn("Host", calls[0][0].headers)
        self.assertEqual(calls[1][0].headers["Host"], "bakata.store")
        # The fallback itself must also be a direct 200: redirect/5xx/unreachable fail.
        for outcome, reason in ((http_error(301), "smoke-redirect"),
                                (http_error(500), "smoke-http")):
            calls, caught = attempt([dns_error(), outcome])
            self.assertEqual(len(calls), 2)
            self.assertIsInstance(caught, ValueError)
            self.assertEqual(str(caught), reason)
        calls, caught = attempt([dns_error(), dns_error()])
        self.assertEqual(len(calls), 2)
        self.assertIsInstance(caught, urllib.error.URLError)
        # Without a fallback, even a DNS failure fails.
        calls, caught = attempt([dns_error()], fallback_url=None)
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(caught, urllib.error.URLError)
        # Redirect/non-200 answers and non-DNS transport errors from the
        # primary are authoritative: the fallback is never attempted.
        for outcome, reason in ((http_error(301), "smoke-redirect"),
                                (http_error(500), "smoke-http")):
            calls, caught = attempt([outcome])
            self.assertEqual(len(calls), 1)
            self.assertIsInstance(caught, ValueError)
            self.assertEqual(str(caught), reason)
        calls, caught = attempt([urllib.error.URLError(
            ConnectionRefusedError(111, "connection-refused"))])
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(caught, urllib.error.URLError)


def backup_fixture(root, stamp="20261209T120000Z"):
    folder = Path(root) / f"backup-{stamp}"
    folder.mkdir(parents=True)
    with gzip.open(folder / "database.sql.gz", "wb") as stream:
        stream.write(b"CREATE TABLE t (id int);\n")
    with tarfile.open(folder / "wordpress.tar.gz", "w:gz") as archive:
        data = b"<?php // wp-config"
        info = tarfile.TarInfo("wordpress/wp-config.php")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    (folder / "SHA256SUMS").write_text(
        "".join(f"{ex.digest(folder / name)}  {name}\n" for name in ex.BACKUP_FILES),
        encoding="ascii")
    return folder


def release_fixture(root, name="release-1", content="<?php echo 1;"):
    release = Path(root) / name
    release.mkdir(parents=True)
    (release / "index.php").write_text(content, encoding="utf-8")
    manifest = {"schema": ex.RELEASE_SCHEMA,
                "files": {"index.php": ex.digest(release / "index.php")}}
    (release / "release-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return release


class BackupTests(unittest.TestCase):
    def test_valid_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = ex.verify_backup(backup_fixture(tmp), NOW)
            self.assertEqual(receipt["captured"], "2026-12-09T12:00:00+00:00")
            self.assertEqual(len(receipt["database_sha256"]), 64)

    def test_backup_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = backup_fixture(tmp)
            with gzip.open(folder / "database.sql.gz", "ab") as stream:
                stream.write(b"tampered")
            with self.assertRaisesRegex(ValueError, "backup-checksum-mismatch"):
                ex.verify_backup(folder, NOW)
            folder = backup_fixture(tmp, "20261209T121500Z")
            (folder / "SHA256SUMS").write_text("", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "incomplete-backup"):
                ex.verify_backup(folder, NOW)

    def test_backup_must_be_fresh_and_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = backup_fixture(tmp, "20261208T000000Z")
            with self.assertRaisesRegex(ValueError, "backup-too-old"):
                ex.verify_backup(old, NOW)
            folder = backup_fixture(tmp, "20261209T140000Z")
            with self.assertRaisesRegex(ValueError, "backup-too-old"):
                ex.verify_backup(folder, NOW)  # future beyond tolerance
            folder = backup_fixture(tmp, "20261209T120500Z")
            (folder / "database.sql.gz").write_bytes(b"not gzip")
            (folder / "SHA256SUMS").write_text(
                "".join(f"{ex.digest(folder / n)}  {n}\n" for n in ex.BACKUP_FILES), encoding="ascii")
            with self.assertRaises((ValueError, OSError)):
                ex.verify_backup(folder, NOW)

    @unittest.skipUnless(os.name == "posix", "symlink rejection is verified on Linux")
    def test_backup_directory_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "invalid-backup"):
                ex.verify_backup(Path(tmp) / "backup-20261209T120000Z", NOW)
            folder = backup_fixture(tmp)
            link = Path(tmp) / "backup-link"
            link.symlink_to(folder, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "invalid-backup"):
                ex.verify_backup(link, NOW)


class ReleaseTests(unittest.TestCase):
    def test_valid_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ex.verify_release(release_fixture(tmp))["files"], 1)

    def test_release_traversal_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = release_fixture(tmp)
            manifest = json.loads((release / "release-manifest.json").read_text())
            for files in ({"../escape": "a" * 64}, {"/abs": "a" * 64},
                          {"index.php": "b" * 64}, {"missing": "a" * 64}):
                (release / "release-manifest.json").write_text(
                    json.dumps(dict(manifest, files=files)), encoding="utf-8")
                with self.assertRaises(ValueError):
                    ex.verify_release(release)

    @unittest.skipUnless(os.name == "posix", "symlink rejection is verified on Linux")
    def test_release_must_be_real_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = release_fixture(tmp)
            link = Path(tmp) / "link"
            link.symlink_to(release, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "invalid-release"):
                ex.verify_release(link)


@unittest.skipUnless(os.name == "posix", "atomic pointer switch requires symlinks")
class PointerTests(unittest.TestCase):
    def test_atomic_switch_returns_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = release_fixture(tmp, "r1"), release_fixture(tmp, "r2")
            current = Path(tmp) / "current"
            self.assertIsNone(ex._point(current, first))
            self.assertEqual(ex._point(current, second), first)
            self.assertEqual(Path(os.readlink(current)), second)
            self.assertFalse((Path(tmp) / "current.next").exists())

    def test_unsafe_pointer_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = release_fixture(tmp)
            current = Path(tmp) / "current"
            current.write_text("not a link")
            with self.assertRaisesRegex(ValueError, "current-not-symlink"):
                ex._point(current, release)
            current.unlink()
            (Path(tmp) / "current.next").symlink_to(release)
            with self.assertRaisesRegex(ValueError, "staging-pointer-exists"):
                ex._point(current, release)
            with self.assertRaisesRegex(ValueError, "invalid-release-target"):
                ex._point(current, Path(tmp) / "missing")


@unittest.skipUnless(os.name == "posix", "atomic pointer switch requires symlinks")
class InstallTests(unittest.TestCase):
    def run_install(self, root, release, backup, smoke):
        return ex.install(release=release, backup=backup, current=root / "current",
                          journal=root / "state/journal.json",
                          marker=root / "state/installation-in-progress",
                          lock_factory=contextlib.nullcontext, smoke=smoke, now=NOW)

    def test_success_and_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup, first, second = backup_fixture(root), release_fixture(root, "r1"), release_fixture(root, "r2")
            ex._point(root / "current", first)
            receipt = self.run_install(root, second, backup, lambda: None)
            self.assertTrue(receipt["verified"])
            self.assertEqual(Path(os.readlink(root / "current")), second)
            self.assertEqual(ex.read_journal(root / "state/journal.json")["state"], "succeeded")
            self.assertFalse((root / "state/installation-in-progress").exists())

    def test_smoke_failure_rolls_back_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup, first, second = backup_fixture(root), release_fixture(root, "r1"), release_fixture(root, "r2")
            ex._point(root / "current", first)
            with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
                self.run_install(root, second, backup, lambda: (_ for _ in ()).throw(RuntimeError()))
            self.assertEqual(Path(os.readlink(root / "current")), first)
            self.assertEqual(ex.read_journal(root / "state/journal.json")["state"], "rolled-back")
            self.assertFalse((root / "state/installation-in-progress").exists())

    def test_no_switch_without_backup_or_with_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup, release = backup_fixture(root), release_fixture(root)
            ex._point(root / "current", release)
            bad = backup_fixture(root, "20261201T000000Z")
            with self.assertRaisesRegex(ValueError, "backup-too-old"):
                self.run_install(root, release, bad, lambda: None)
            self.assertEqual(Path(os.readlink(root / "current")), release)
            (root / "state").mkdir(exist_ok=True)
            (root / "state/installation-in-progress").write_text("x")
            with self.assertRaisesRegex(ValueError, "installation-marker-present"):
                self.run_install(root, release, backup, lambda: None)


@unittest.skipUnless(os.name == "posix", "atomic pointer switch requires symlinks")
class RecoveryTests(unittest.TestCase):
    def test_interrupted_switch_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = release_fixture(root, "r1"), release_fixture(root, "r2")
            journal, current = root / "journal.json", root / "current"
            ex._point(current, first)
            ex.write_journal(journal, {"schema": ex.RECEIPT_SCHEMA, "state": "verifying",
                                       "target": str(second), "previous": str(first)})
            ex._point(current, second)
            result = ex.recover(current=current, journal=journal)
            self.assertEqual(result["state"], "rolled-back")
            self.assertEqual(Path(os.readlink(current)), first)
            self.assertEqual(ex.read_journal(journal)["state"], "rolled-back")
            self.assertEqual(ex.recover(current=current, journal=journal)["state"], "rolled-back")

    def test_ambiguous_pointer_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = release_fixture(root, "r1"), release_fixture(root, "r2")
            journal, current = root / "journal.json", root / "current"
            ex._point(current, first)
            ex.write_journal(journal, {"schema": ex.RECEIPT_SCHEMA, "state": "switching",
                                       "target": str(second), "previous": "c" * 40})
            self.assertEqual(ex.recover(current=current, journal=journal)["state"], "reconciliation-required")
            self.assertEqual(ex.read_journal(journal)["state"], "reconciliation-required")
            self.assertEqual(ex.journal_block(journal), "reconciliation-required")
            self.assertEqual(ex.recover(current=current, journal=root / "absent.json")["state"], "nothing-to-recover")


@unittest.skipUnless(os.name == "posix", "flock semantics are POSIX")
class LockTests(unittest.TestCase):
    def test_lock_excludes_and_checks_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "ops.lock"
            with ex.operations_lock(lock):
                with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
                    with ex.operations_lock(lock):
                        pass
            lock.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "unsafe-lock"):
                with ex.operations_lock(lock):
                    pass


@unittest.skipUnless(os.name == "posix", "atomic pointer switch requires symlinks")
class CliTests(unittest.TestCase):
    def test_activation_gate_then_transaction_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", release)
            blocked = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                     smoke=lambda: None, now=NOW)
            self.assertEqual((blocked["state"], blocked["reason"]), ("blocked", "runtime-activation-pending"))
            self.assertFalse((root / "ledger.jsonl").exists())
            (root / "runtime-consumes-current").write_text("active")
            receipt = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                     smoke=lambda: None, now=NOW)
            self.assertEqual(receipt["state"], "succeeded")
            self.assertTrue(receipt["verified"])
            self.assertEqual(json.loads((root / "ledger.jsonl").read_text().splitlines()[-1])["state"], "succeeded")

    def test_durable_reconciliation_latch_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            (root / "runtime-consumes-current").write_text("active")
            ex.write_journal(root / "journal.json", {"schema": ex.RECEIPT_SCHEMA, "state": "verifying",
                                                     "target": str(root / "releases" / (SHA + "-digest")),
                                                     "previous": None})
            result = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                    smoke=lambda: None, now=NOW)
            self.assertEqual((result["state"], result["reason"]), ("blocked", "reconciliation-required"))
            self.assertFalse((root / "ledger.jsonl").exists())

    def test_ambiguous_release_and_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runtime-consumes-current").write_text("active")
            release_fixture(root / "releases", SHA + "-one")
            release_fixture(root / "releases", SHA + "-two")
            backup_fixture(root / "backups")
            self.assertEqual(ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                            smoke=lambda: None, now=NOW)["reason"],
                             "release-selection-ambiguous")
            for sha, cid in (("short", "c" * 64), (SHA, "short")):
                with self.assertRaises(ValueError):
                    ex.cli_install(sha=sha, correlation_id=cid, base=root, smoke=lambda: None, now=NOW)

    def test_runtime_callback_creates_marker_only_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", release)
            calls = []
            receipt = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                     smoke=lambda: None, runtime_apply=lambda value: calls.append(value),
                                     migration_policy="backward-compatible", now=NOW)
            self.assertEqual(receipt["state"], "succeeded")
            self.assertTrue(receipt["marker_created"])
            self.assertEqual(calls, [release])
            marker = root / "runtime-consumes-current"
            self.assertTrue(marker.is_file())
            if os.name == "posix":
                self.assertEqual(marker.stat().st_mode & 0o777, 0o400)

    def test_runtime_callback_failure_leaves_no_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous = release_fixture(root / "releases", "b" * 40 + "-digest")
            target = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", previous)
            def runtime(release):
                if release == target:
                    raise RuntimeError("injected")
            with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
                ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root, smoke=lambda: None,
                               runtime_apply=runtime, migration_policy="backward-compatible",
                               now=NOW)
            self.assertFalse((root / "runtime-consumes-current").exists())

    def test_interruption_after_runtime_before_marker_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", release)
            calls = []
            def runtime(value):
                calls.append(value)
            def smoke():
                raise KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):
                ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root, smoke=smoke,
                               runtime_apply=runtime, migration_policy="backward-compatible",
                               now=NOW)
            marker = root / "runtime-consumes-current"
            self.assertFalse(marker.exists())
            result = ex.recover(current=root / "current", journal=root / "journal.json",
                                marker=root / "installation-in-progress",
                                lock_factory=lambda: ex.operations_lock(root / "ops.lock"),
                                runtime_apply=runtime, smoke=lambda: None)
            self.assertEqual(result["state"], "rolled-back")
            self.assertFalse(marker.exists())
            self.assertFalse((root / "installation-in-progress").exists())
            self.assertEqual(len(calls), 2)

    def test_marker_failure_latches_after_runtime_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", release)
            with patch.object(ex, "_create_activation", side_effect=OSError("injected")):
                with self.assertRaisesRegex(ValueError, "activation-record-failed"):
                    ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                   smoke=lambda: None, runtime_apply=lambda value: None,
                                   migration_policy="backward-compatible", now=NOW)
            self.assertFalse((root / "runtime-consumes-current").exists())
            self.assertEqual(ex.read_journal(root / "journal.json")["state"],
                             "reconciliation-required")

    def test_unverified_current_blocks_before_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            result = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                    smoke=lambda: None, runtime_apply=lambda value: None,
                                    migration_policy="backward-compatible", now=NOW)
            self.assertEqual(result["reason"], "runtime-current-unverified")

    def test_callable_policy_must_bind_selected_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            release = release_fixture(root / "releases", SHA + "-digest")
            backup_fixture(root / "backups")
            ex._point(root / "current", release)
            def policy(value):
                raise ValueError("unbound")
            result = ex.cli_install(sha=SHA, correlation_id="c" * 64, base=root,
                                    smoke=lambda: None, runtime_apply=lambda value: None,
                                    migration_policy=policy, now=NOW)
            self.assertEqual(result["reason"], "migration-policy-unverified")

    def test_main_passes_runtime_hook_and_policy(self):
        callback = lambda release: None
        policy = lambda release: "backward-compatible"
        with patch.object(ex, "cli_install", return_value={"state": "succeeded"}) as call:
            ex.main(["--sha", SHA, "--correlation-id", "c" * 64],
                    runtime_apply=callback, migration_policy=policy)
        call.assert_called_once_with(sha=SHA, correlation_id="c" * 64, base=None,
                                     runtime_apply=callback, migration_policy=policy, smoke=None)


if __name__ == "__main__":
    unittest.main()
