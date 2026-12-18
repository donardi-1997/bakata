"""Offline tests for the reproducible inert Host Agent package.

Miniature git repositories are built in temp directories; no network,
no AWS, no systemd activation. ``systemd-analyze verify`` runs only
where the binary exists (Linux/WSL) and is skipped with an explicit
reason elsewhere (e.g. Windows).
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bakata_hostagent_package as pkg  # noqa: E402

SERVICE = """[Unit]
Description=Bakata Host Agent test service (%i)

[Service]
Type=simple
ExecStart=/bin/true

[Install]
WantedBy=multi-user.target
"""

PATH_UNIT = """[Unit]
Description=Bakata Host Agent test path (%i)

[Path]
PathChanged=/tmp/bakata-host-agent-test-signal.json
Unit=bakata-host-agent-test@%i.service

[Install]
WantedBy=multi-user.target
"""

FIXTURE_FILES = {
    "infra/host-agent/host_agent_sdk.py": "SDK = 1\n",
    "infra/host-agent/host_agent_clock.py": "CLOCK = 2\n",
    "infra/host-agent/host_agent_cli.py": "CLI = 3\n",
    "infra/host-agent/README.md": "# fixture\n",
    "infra/host-agent/systemd/bakata-host-agent-test@.service": SERVICE,
    "infra/host-agent/systemd/bakata-host-agent-test@.path": PATH_UNIT,
}


def git(repo, *args):
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


def make_repo(base: Path, files=None) -> Path:
    repo = base / "repo"
    repo.mkdir(parents=True)
    for relative, content in (files or FIXTURE_FILES).items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(
        repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "fixture",
    )
    return repo


def commit_all(repo: Path, message="change"):
    git(repo, "add", "-A")
    git(
        repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", message,
    )
    return git(repo, "rev-parse", "HEAD")


def zip_entries(package_path: Path):
    with zipfile.ZipFile(package_path) as archive:
        entries = []
        for info in archive.infolist():
            entries.append(
                (info.filename, archive.read(info),
                 stat.S_IMODE(info.external_attr >> 16),
                 tuple(info.date_time))
            )
        return entries


def write_zip(path: Path, entries):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content, mode_value, date_time in entries:
            info = zipfile.ZipInfo(name, date_time)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = (stat.S_IFREG | mode_value) << 16
            archive.writestr(info, content)
    return path


def canonical(value) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True,
                   separators=(",", ":"))
        + "\n"
    ).encode("ascii")


def symlink_probe(case: unittest.TestCase, base: Path):
    probe = base / "probe-link"
    target = base / "probe-target"
    target.mkdir(exist_ok=True)
    try:
        os.symlink(str(target), str(probe), target_is_directory=True)
    except (OSError, NotImplementedError):
        case.skipTest("symlink creation is not permitted on this platform")
    probe.unlink()


def make_directory_redirect(case: unittest.TestCase, link: Path, target: Path):
    """Create a directory symlink (POSIX) or NTFS junction (Windows)."""
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            case.skipTest(
                "NTFS junction creation failed: " + result.stderr.strip()
            )
        return link
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except (OSError, NotImplementedError):
        case.skipTest("symlink creation is not permitted on this platform")
    return link


def remove_directory_redirect(link: Path):
    try:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink()
    except OSError:
        pass


ROLLBACK_WORKER = r"""
import json
import os
from pathlib import Path
import sys
import time

module_dir, gate_dir, destdir, target, worker_id = sys.argv[1:6]
sys.path.insert(0, module_dir)
import bakata_hostagent_package as pkg

gate = Path(gate_dir)
target = Path(target)
(gate / (worker_id + ".ready")).write_text("ready", encoding="ascii")
deadline = time.monotonic() + 20
while not (gate / "go").exists():
    if time.monotonic() > deadline:
        raise SystemExit(3)
    time.sleep(0.01)
if os.environ.get("F2_SLOW_ROLLBACK") == "1":
    original_rmtree = pkg.shutil.rmtree

    def slow_rmtree(path, *args, **kwargs):
        if Path(path) == target:
            time.sleep(1.5)
        return original_rmtree(path, *args, **kwargs)

    pkg.shutil.rmtree = slow_rmtree
try:
    result = pkg.rollback_install(Path(destdir), target)
except pkg.PackageError as exc:
    print(json.dumps({"decision": "blocked", "reason": str(exc)}),
          flush=True)
    raise SystemExit(2)
print(json.dumps(result, sort_keys=True), flush=True)
"""


class PackageFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="hostagent-pkg-")
        self.base = Path(self._tmp.name)
        self.repo = make_repo(self.base)
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.output = self.base / "outside" / "bakata-host-agent.zip"
        self.output.parent.mkdir()
        self.manifest = Path(str(self.output) + ".manifest.json")
        self.report = pkg.build_package(
            self.repo, self.output, self.commit, self.manifest
        )

    def tearDown(self):
        self._tmp.cleanup()

    def entries(self):
        return zip_entries(self.output)

    def manifest_bytes(self):
        for name, content, _mode, _when in self.entries():
            if name == pkg.MANIFEST_NAME:
                return content
        raise AssertionError("internal manifest missing")

    def tampered(self, name, entries):
        destination = self.base / "outside" / name
        write_zip(destination, entries)
        return destination

    def mutated_package(self, mutator, name):
        manifest = json.loads(self.manifest_bytes())
        mutator(manifest)
        entries = []
        for entry_name, content, mode, when in self.entries():
            if entry_name == pkg.MANIFEST_NAME:
                content = canonical(manifest)
            entries.append((entry_name, content, mode, when))
        return self.tampered(name, sorted(entries))


class BuildReproducibilityTests(PackageFixture):
    def test_same_digest_from_two_clean_copies(self):
        copy_root = self.base / "copy"
        shutil.copytree(self.repo, copy_root)
        self.assertEqual(git(copy_root, "rev-parse", "HEAD"), self.commit)
        second_output = self.base / "outside" / "second-build.zip"
        second_manifest = self.base / "outside" / "second-build.json"
        second = pkg.build_package(
            copy_root, second_output, self.commit, second_manifest
        )
        self.assertEqual(second["package_sha256"], self.report["package_sha256"])
        self.assertEqual(
            second_output.read_bytes(), self.output.read_bytes()
        )
        self.assertEqual(second["source_tree"], self.report["source_tree"])

    def test_digest_changes_when_content_changes(self):
        other = self.base / "changed"
        shutil.copytree(self.repo, other)
        (other / "infra/host-agent/host_agent_sdk.py").write_text(
            "SDK = 99\n", encoding="utf-8", newline="\n"
        )
        new_commit = commit_all(other, "sdk change")
        out = self.base / "outside" / "changed.zip"
        man = self.base / "outside" / "changed.json"
        report = pkg.build_package(other, out, new_commit, man)
        self.assertNotEqual(report["package_sha256"], self.report["package_sha256"])
        self.assertEqual(report["source_commit"], new_commit)

    def test_manifest_shape_and_scope(self):
        self.assertEqual(self.report["decision"], "built")
        self.assertEqual(self.report["file_count"], len(FIXTURE_FILES))
        self.assertEqual(self.report["source_commit"], self.commit)
        self.assertEqual(len(self.report["source_tree"]), 40)
        internal = json.loads(self.manifest_bytes())
        self.assertEqual(internal["schema"], pkg.SCHEMA)
        self.assertEqual(
            [row["path"] for row in internal["files"]],
            sorted(FIXTURE_FILES),
        )
        for row in internal["files"]:
            self.assertEqual(row["mode"], "0644")
            self.assertEqual(
                row["sha256"],
                hashlib.sha256(
                    FIXTURE_FILES[row["path"]].encode("utf-8")
                ).hexdigest(),
            )
        external = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual(external["schema"], pkg.EXTERNAL_SCHEMA)
        self.assertEqual(
            external["artifact"]["sha256"], self.report["package_sha256"]
        )
        self.assertEqual(
            external["artifact"]["manifest_sha256"],
            hashlib.sha256(self.manifest_bytes()).hexdigest(),
        )

    def test_package_contains_only_allowed_paths(self):
        names = [name for name, _c, _m, _w in self.entries()]
        self.assertEqual(names, sorted(names))
        for name in names:
            if name == pkg.MANIFEST_NAME:
                continue
            self.assertTrue(pkg._path_allowed(name), name)
            self.assertNotIn("__pycache__", name)
            self.assertNotIn(".git", name.split("/"))
            self.assertFalse(name.endswith((".pyc", ".pem", ".key")))
        self.assertIn("infra/host-agent/host_agent_sdk.py", names)
        self.assertIn("infra/host-agent/host_agent_clock.py", names)

    def test_zip_metadata_is_deterministic(self):
        for _name, _content, mode_value, when in self.entries():
            self.assertEqual(when, (1980, 1, 1, 0, 0, 0))
            self.assertIn(mode_value, (0o644, 0o755))

    def test_systemd_socket_template_is_packaged(self):
        other = self.base / "socket-repo"
        shutil.copytree(self.repo, other)
        socket_name = (
            "infra/host-agent/systemd/bakata-host-agent-sts-broker.socket"
        )
        (other / socket_name).write_text(
            "[Unit]\nDescription=STS broker\n[Socket]\n"
            "ListenStream=/run/bakata-host-agent-sts.sock\n",
            encoding="utf-8", newline="\n",
        )
        new_commit = commit_all(other, "add socket unit")
        out = self.base / "outside" / "socket.zip"
        manifest = self.base / "outside" / "socket.json"
        report = pkg.build_package(other, out, new_commit, manifest)
        self.assertEqual(report["file_count"], len(FIXTURE_FILES) + 1)
        names = [entry[0] for entry in zip_entries(out)]
        self.assertIn(socket_name, names)
        verified = pkg.verify_package(
            out, manifest, expected_package_sha256=report["package_sha256"]
        )
        self.assertEqual(verified["decision"], "verified")


class BuildGateTests(PackageFixture):
    def test_mismatched_source_commit_aborts_without_artifact(self):
        (self.repo / "infra/host-agent/host_agent_sdk.py").write_text(
            "SDK = 2\n", encoding="utf-8", newline="\n"
        )
        other_commit = commit_all(self.repo, "second")
        out = self.base / "outside" / "mismatch.zip"
        man = self.base / "outside" / "mismatch.json"
        with self.assertRaises(pkg.PackageError):
            pkg.build_package(self.repo, out, self.commit, man)
        self.assertFalse(out.exists())
        self.assertFalse(man.exists())
        self.assertNotEqual(other_commit, self.commit)

    def test_dirty_tree_aborts_without_artifact(self):
        sdk = self.repo / "infra/host-agent/host_agent_sdk.py"
        sdk.write_text("SDK = 'dirty'\n", encoding="utf-8", newline="\n")
        out = self.base / "outside" / "dirty.zip"
        man = self.base / "outside" / "dirty.json"
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.build_package(self.repo, out, self.commit, man)
        self.assertEqual(str(caught.exception), "source-tree-dirty")
        self.assertFalse(out.exists())
        self.assertFalse(man.exists())

    def test_unknown_commit_aborts(self):
        out = self.base / "outside" / "unknown.zip"
        with self.assertRaises(pkg.PackageError):
            pkg.build_package(self.repo, out, "0" * 40, out.with_suffix(".json"))
        self.assertFalse(out.exists())

    def test_existing_output_aborts(self):
        with self.assertRaises(pkg.PackageError):
            pkg.build_package(
                self.repo, self.output, self.commit,
                self.base / "outside" / "other.json",
            )


class VerifyTests(PackageFixture):
    def test_verify_ok_internal_external_and_expected(self):
        report = pkg.verify_package(
            self.output, self.manifest,
            expected_package_sha256=self.report["package_sha256"],
            expected_source_commit=self.commit,
        )
        self.assertEqual(report["decision"], "verified")
        self.assertEqual(report["file_count"], len(FIXTURE_FILES))
        internal_only = pkg.verify_package(self.output)
        self.assertEqual(
            internal_only["package_sha256"], self.report["package_sha256"]
        )

    def test_content_byte_tamper_rejected(self):
        entries = []
        for name, content, mode, when in self.entries():
            if name.endswith("host_agent_sdk.py"):
                content = content.replace(b"SDK = 1", b"SDK = 9")
            entries.append((name, content, mode, when))
        bad = self.tampered("content.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_manifest_byte_tamper_rejected(self):
        manifest = json.loads(self.manifest_bytes())
        sha = manifest["files"][0]["sha256"]
        manifest["files"][0]["sha256"] = ("0" if sha[0] != "0" else "1") + sha[1:]
        entries = []
        for name, content, mode, when in self.entries():
            if name == pkg.MANIFEST_NAME:
                content = canonical(manifest)
            entries.append((name, content, mode, when))
        bad = self.tampered("manifest.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_extra_file_rejected(self):
        entries = self.entries()
        entries.append(
            ("infra/host-agent/host_agent_extra.py", b"X = 1\n",
             0o644, (1980, 1, 1, 0, 0, 0))
        )
        bad = self.tampered("extra.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_missing_file_rejected(self):
        entries = [
            entry for entry in self.entries()
            if not entry[0].endswith("host_agent_clock.py")
        ]
        bad = self.tampered("missing.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_mode_tamper_rejected(self):
        entries = []
        for name, content, mode, when in self.entries():
            if name.endswith("host_agent_sdk.py"):
                mode = 0o755
            entries.append((name, content, mode, when))
        bad = self.tampered("mode.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_external_manifest_digest_tamper_rejected(self):
        external = json.loads(self.manifest.read_text(encoding="utf-8"))
        sha = external["artifact"]["sha256"]
        external["artifact"]["sha256"] = ("0" if sha[0] != "0" else "1") + sha[1:]
        bad_manifest = self.base / "outside" / "bad-manifest.json"
        bad_manifest.write_bytes(canonical(external))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(self.output, bad_manifest)


class InstallTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage"

    def test_install_inert_under_destdir_only(self):
        receipt = pkg.install_package(
            self.output, self.manifest, self.destdir, verify_units=True
        )
        self.assertEqual(receipt["decision"], "installed-inert")
        self.assertFalse(receipt["activated"])
        self.assertFalse(receipt["daemon_reload_executed"])
        target = self.destdir / "opt" / receipt["target_name"]
        self.assertTrue(target.is_dir())
        self.assertEqual(
            receipt["target_name"],
            f"bakata-host-agent-{self.commit[:12]}"
            f"-{self.report['package_sha256'][:12]}",
        )
        for relative, content in FIXTURE_FILES.items():
            installed = target / relative
            self.assertEqual(
                installed.read_bytes(), content.encode("utf-8"), relative
            )
            if os.name == "posix":
                self.assertEqual(
                    stat.S_IMODE(installed.stat().st_mode), 0o644, relative
                )
        self.assertTrue((target / pkg.MANIFEST_NAME).is_file())
        self.assertTrue((target / pkg.INSTALL_RECEIPT_NAME).is_file())
        self.assertFalse((self.destdir / "opt" / pkg.LINK_NAME).exists())
        self.assertEqual(
            [p.name for p in self.destdir.iterdir()], ["opt"]
        )
        if shutil.which("systemd-analyze") is None:
            self.assertEqual(
                receipt["systemd_analyze"]["status"], "skipped"
            )
        else:
            self.assertEqual(
                receipt["systemd_analyze"]["status"], "passed"
            )

    def test_install_aborts_when_target_exists_and_preserves_it(self):
        first = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        target = self.destdir / "opt" / first["target_name"]
        sdk = target / "infra/host-agent/host_agent_sdk.py"
        before = hashlib.sha256(sdk.read_bytes()).hexdigest()
        with self.assertRaises(pkg.PackageError):
            pkg.install_package(self.output, self.manifest, self.destdir)
        self.assertEqual(
            hashlib.sha256(sdk.read_bytes()).hexdigest(), before
        )

    def test_tampered_artifact_installs_nothing(self):
        entries = []
        for name, content, mode, when in self.entries():
            if name.endswith("host_agent_sdk.py"):
                content = content.replace(b"SDK = 1", b"SDK = 9")
            entries.append((name, content, mode, when))
        bad = self.tampered("bad-install.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.install_package(bad, None, self.destdir)
        target_name = (
            f"bakata-host-agent-{self.commit[:12]}"
            f"-{self.report['package_sha256'][:12]}"
        )
        self.assertFalse((self.destdir / "opt" / target_name).exists())

    def test_activate_link_only_when_requested(self):
        symlink_probe(self, self.base)
        receipt = pkg.install_package(
            self.output, self.manifest, self.destdir, activate_link=True
        )
        link = self.destdir / "opt" / pkg.LINK_NAME
        self.assertTrue(link.is_symlink())
        self.assertEqual(
            link.resolve(),
            (self.destdir / "opt" / receipt["target_name"]).resolve(),
        )
        self.assertTrue(receipt["link_created"])


class RollbackTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage"
        self.receipt = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        self.target = self.destdir / "opt" / self.receipt["target_name"]

    def test_rollback_removes_only_own_install_and_keeps_record(self):
        neighbour = self.destdir / "opt" / "unrelated-keep"
        neighbour.mkdir()
        (neighbour / "keep.txt").write_text("keep\n", encoding="utf-8")
        result = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(result["decision"], "rolled-back")
        self.assertFalse(self.target.exists())
        self.assertEqual(
            (neighbour / "keep.txt").read_text(encoding="utf-8"), "keep\n"
        )
        record = Path(result["record"])
        self.assertTrue(record.is_file())
        self.assertTrue(
            str(record).startswith(str(self.destdir / "opt"))
        )
        data = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], pkg.ROLLBACK_RECORD_SCHEMA)
        self.assertEqual(
            data["package_sha256"], self.report["package_sha256"]
        )

    def test_reinstall_and_second_rollback_keeps_both_records(self):
        records_dir = self.destdir / "opt" / pkg.ROLLBACK_DIR_NAME
        first = pkg.rollback_install(self.destdir, self.target)
        self.assertFalse(self.target.exists())
        first_record = Path(first["record"])
        first_bytes = first_record.read_bytes()

        second_receipt = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        self.assertEqual(
            second_receipt["target_name"], self.receipt["target_name"]
        )
        second_target = (
            self.destdir / "opt" / second_receipt["target_name"]
        )
        self.assertTrue(second_target.is_dir())

        second = pkg.rollback_install(self.destdir, second_target)
        self.assertFalse(second_target.exists())
        records = sorted(records_dir.glob("*.json"))
        self.assertEqual(len(records), 2)
        self.assertEqual(
            {str(first_record), second["record"]},
            {str(path) for path in records},
        )
        # Historical records are never overwritten or deleted.
        self.assertEqual(first_record.read_bytes(), first_bytes)
        for record_path in records:
            data = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(
                data["package_sha256"], self.report["package_sha256"]
            )

        # A tampered tree still refuses rollback and writes nothing.
        third = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        target = self.destdir / "opt" / third["target_name"]
        sdk = target / "infra/host-agent/host_agent_sdk.py"
        sdk.write_text("SDK = 'tampered'\n", encoding="utf-8", newline="\n")
        with self.assertRaises(pkg.PackageError):
            pkg.rollback_install(self.destdir, target)
        self.assertTrue(sdk.exists())
        self.assertEqual(len(list(records_dir.glob("*.json"))), 2)

    def test_rollback_removes_link_pointing_to_target(self):
        symlink_probe(self, self.base)
        link = self.destdir / "opt" / pkg.LINK_NAME
        os.symlink(
            str(self.target), str(link), target_is_directory=True
        )
        result = pkg.rollback_install(self.destdir, self.target)
        self.assertTrue(result["link_removed"])
        self.assertFalse(link.exists() or link.is_symlink())

    def test_rollback_refuses_foreign_tree(self):
        foreign = (
            self.destdir / "opt"
            / "bakata-host-agent-000000000000-000000000000"
        )
        foreign.mkdir()
        marker = foreign / "not-ours.txt"
        marker.write_text("foreign\n", encoding="utf-8")
        with self.assertRaises(pkg.PackageError):
            pkg.rollback_install(self.destdir, foreign)
        self.assertEqual(
            marker.read_text(encoding="utf-8"), "foreign\n"
        )

    def test_rollback_refuses_tampered_install(self):
        sdk = self.target / "infra/host-agent/host_agent_sdk.py"
        sdk.write_text("SDK = 'tampered'\n", encoding="utf-8", newline="\n")
        with self.assertRaises(pkg.PackageError):
            pkg.rollback_install(self.destdir, self.target)
        self.assertTrue(sdk.exists())

    def test_rollback_refuses_target_outside_destdir(self):
        with self.assertRaises(pkg.PackageError):
            pkg.rollback_install(self.destdir, self.repo)
        self.assertTrue((self.repo / "infra").is_dir())


@unittest.skipUnless(
    shutil.which("systemd-analyze") and os.name == "posix",
    "systemd-analyze verify requires a Linux host (run under WSL)",
)
class SystemdVerifyTests(PackageFixture):
    def test_verify_units_passes_on_linux(self):
        destdir = self.base / "stage-units"
        receipt = pkg.install_package(
            self.output, self.manifest, destdir, verify_units=True
        )
        self.assertEqual(receipt["systemd_analyze"]["status"], "passed")
        self.assertEqual(
            sorted(receipt["systemd_analyze"]["units"]),
            [
                "bakata-host-agent-test@.path",
                "bakata-host-agent-test@.service",
            ],
        )


class MalformedManifestTests(PackageFixture):
    def test_malformed_mode_types_rejected_closed(self):
        cases = [
            ("list", []),
            ("dict", {"mode": "0644"}),
            ("int", 420),
            ("null", None),
        ]
        for label, value in cases:
            with self.subTest(mode=label):
                bad = self.mutated_package(
                    lambda m, v=value: m["files"][0].__setitem__("mode", v),
                    f"mode-{label}.zip",
                )
                with self.assertRaises(pkg.PackageError):
                    pkg.verify_package(bad)
                destdir = self.base / f"stage-mode-{label}"
                with self.assertRaises(pkg.PackageError):
                    pkg.install_package(bad, None, destdir)
                self.assertFalse(destdir.exists())

    def test_malformed_commit_and_digest_types_rejected(self):
        cases = [
            ("commit-int", lambda m: m.__setitem__("source_commit", 123)),
            ("commit-list", lambda m: m.__setitem__("source_commit", ["a" * 40])),
            ("commit-null", lambda m: m.__setitem__("source_commit", None)),
            ("sha-int", lambda m: m["files"][0].__setitem__("sha256", 99)),
            ("sha-list",
             lambda m: m["files"][0].__setitem__("sha256", ["0" * 64])),
        ]
        for label, mutator in cases:
            with self.subTest(case=label):
                bad = self.mutated_package(mutator, f"typed-{label}.zip")
                with self.assertRaises(pkg.PackageError):
                    pkg.verify_package(bad)

    def test_cli_malformed_mode_is_blocked_exit_2(self):
        bad = self.mutated_package(
            lambda m: m["files"][0].__setitem__("mode", []),
            "mode-cli.zip",
        )
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            result = pkg.main(["verify", "--artifact", str(bad)])
        self.assertEqual(result, 2)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["decision"], "blocked")
        self.assertEqual(payload["reason"], "manifest-files-invalid")

    def test_malformed_installed_receipt_rejected_on_rollback(self):
        destdir = self.base / "stage-receipt"
        receipt = pkg.install_package(
            self.output, self.manifest, destdir
        )
        target = destdir / "opt" / receipt["target_name"]
        receipt_path = target / pkg.INSTALL_RECEIPT_NAME
        original = receipt_path.read_bytes()
        cases = [
            ("package_sha256", 123),
            ("source_commit", ["a" * 40]),
            ("manifest_sha256", None),
        ]
        for field, value in cases:
            with self.subTest(field=field):
                mutated = json.loads(original)
                mutated[field] = value
                receipt_path.write_bytes(canonical(mutated))
                with self.assertRaises(pkg.PackageError):
                    pkg.rollback_install(destdir, target)
                self.assertTrue(target.is_dir())
                records_dir = destdir / "opt" / pkg.ROLLBACK_DIR_NAME
                self.assertFalse(
                    records_dir.exists()
                    and list(records_dir.glob("*.json"))
                )
        receipt_path.write_bytes(original)


class StrictZipMetadataTests(PackageFixture):
    def _write_custom(self, name, *, archive_comment=b"",
                      extra_name=None, comment_name=None):
        destination = self.base / "outside" / name
        with zipfile.ZipFile(
            destination, "w", compression=zipfile.ZIP_STORED
        ) as archive:
            archive.comment = archive_comment
            for entry_name, content, mode, when in self.entries():
                info = zipfile.ZipInfo(entry_name, when)
                info.create_system = 3
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = (stat.S_IFREG | mode) << 16
                if entry_name == extra_name:
                    info.extra = b"UT\x05\x00\x01\x00\x00\x00\x00"
                if entry_name == comment_name:
                    info.comment = b"tamper"
                archive.writestr(info, content)
        return destination

    def test_archive_comment_rejected_without_external_manifest(self):
        bad = self._write_custom(
            "archive-comment.zip", archive_comment=b"tamper"
        )
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_entry_extra_rejected(self):
        bad = self._write_custom(
            "entry-extra.zip",
            extra_name="infra/host-agent/host_agent_sdk.py",
        )
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_entry_comment_rejected(self):
        bad = self._write_custom(
            "entry-comment.zip",
            comment_name="infra/host-agent/host_agent_sdk.py",
        )
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_flag_bits_tamper_rejected(self):
        destination = self.base / "outside" / "flags.zip"
        data = bytearray(self.output.read_bytes())
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            start = 0
            while True:
                index = data.find(signature, start)
                if index < 0:
                    break
                data[index + offset:index + offset + 2] = struct.pack(
                    "<H", 0x0800
                )
                start = index + len(signature)
        destination.write_bytes(bytes(data))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(destination)

    def test_internal_manifest_entry_mode_0755_rejected(self):
        entries = []
        for entry_name, content, mode, when in self.entries():
            if entry_name == pkg.MANIFEST_NAME:
                mode = 0o755
            entries.append((entry_name, content, mode, when))
        bad = self.tampered("manifest-mode.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)

    def test_source_tree_null_or_missing_rejected(self):
        cases = [
            ("null", lambda m: m.__setitem__("source_tree", None)),
            ("missing", lambda m: m.pop("source_tree")),
            ("int", lambda m: m.__setitem__("source_tree", 42)),
        ]
        for label, mutator in cases:
            with self.subTest(case=label):
                bad = self.mutated_package(
                    mutator, f"tree-{label}.zip"
                )
                with self.assertRaises(pkg.PackageError):
                    pkg.verify_package(bad)


class WindowsPathSafetyTests(PackageFixture):
    BAD_NAMES = (
        "infra/host-agent/D:/probe.py",
        "infra/host-agent/C:foo.py",
        "infra/host-agent/COM1.py",
        "infra/host-agent/COM¹.py",
        "infra/host-agent/con.py",
        "infra/host-agent/CONIN$.py",
        "infra/host-agent/CLOCK$.md",
        "infra/host-agent/NUL.md",
        "infra/host-agent/bad\x01name.py",
        "infra/host-agent/host_agent_sdk.py ",
        "infra/host-agent/foo./bar.py",
        "infra/host-agent/<x>.py",
        "infra/host-agent/a|b.py",
        "infra/host-agent/x?.py",
    )

    def test_path_allowed_rejects_windows_unsafe_components(self):
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                self.assertFalse(pkg._path_allowed(name), name)
        self.assertTrue(
            pkg._path_allowed("infra/host-agent/host_agent_sdk.py")
        )
        self.assertTrue(
            pkg._path_allowed("infra/host-agent/host_agent_clock.py")
        )
        self.assertTrue(pkg._path_allowed(
            "infra/host-agent/systemd/bakata-host-agent-poller@.service"
        ))

    def test_safe_join_rejects_escapes_without_creating(self):
        staging = self.base / "staging"
        staging.mkdir()
        for bad in (
            "../escape.py",
            "infra/host-agent/D:/probe.py",
            "infra\\host-agent\\x.py",
        ):
            with self.subTest(name=bad):
                with self.assertRaises(pkg.PackageError):
                    pkg._safe_join(staging, bad, create_parents=True)
        self.assertEqual(list(staging.iterdir()), [])
        good = pkg._safe_join(
            staging,
            "infra/host-agent/host_agent_sdk.py",
            create_parents=True,
        )
        self.assertTrue(
            str(good).startswith(str(staging.resolve()))
        )

    def test_self_consistent_drive_path_package_rejected(self):
        probe = Path("D:/probe.py")
        probe_before = probe.exists() if os.name == "nt" else None
        manifest = json.loads(self.manifest_bytes())
        evil_path = "infra/host-agent/D:/probe.py"
        evil = b"EVIL = 1\n"
        manifest["files"] = sorted(
            manifest["files"] + [{
                "path": evil_path,
                "bytes": len(evil),
                "sha256": hashlib.sha256(evil).hexdigest(),
                "mode": "0644",
            }],
            key=lambda row: row["path"],
        )
        entries = []
        for entry_name, content, mode, when in self.entries():
            if entry_name == pkg.MANIFEST_NAME:
                content = canonical(manifest)
            entries.append((entry_name, content, mode, when))
        entries.append((evil_path, evil, 0o644, (1980, 1, 1, 0, 0, 0)))
        bad = self.tampered("drive.zip", sorted(entries))
        with self.assertRaises(pkg.PackageError):
            pkg.verify_package(bad)
        destdir = self.base / "stage-drive"
        with self.assertRaises(pkg.PackageError):
            pkg.install_package(bad, None, destdir)
        self.assertFalse(destdir.exists())
        if os.name == "nt":
            self.assertEqual(probe.exists(), probe_before)


class RealTreeTests(unittest.TestCase):
    def test_head_tree_scope_matches_package_rules(self):
        result = subprocess.run(
            ["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT),
             "ls-tree", "-r", "--name-only",
             "HEAD", "--", "infra/host-agent"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            self.skipTest("git HEAD unavailable in this checkout")
        names = [line for line in result.stdout.splitlines() if line]
        self.assertTrue(names)
        for required in pkg.REQUIRED_FILES:
            self.assertIn(required, names)
        for name in names:
            self.assertTrue(pkg._path_allowed(name), name)
        for forbidden in ("infra/host-agent/__pycache__/x.pyc",):
            self.assertFalse(pkg._path_allowed(forbidden), forbidden)

    def test_every_systemd_template_in_head_is_packageable(self):
        result = subprocess.run(
            ["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT),
             "ls-tree", "-r", "--name-only",
             "HEAD", "--", "infra/host-agent/systemd"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode == 0:
            names = [line for line in result.stdout.splitlines() if line]
        else:
            directory = ROOT / "infra" / "host-agent" / "systemd"
            if not directory.is_dir():
                self.skipTest("systemd template directory unavailable")
            names = [
                path.relative_to(ROOT).as_posix()
                for path in sorted(directory.iterdir())
                if path.is_file()
            ]
        self.assertTrue(names)
        for name in names:
            self.assertTrue(name.startswith("infra/host-agent/systemd/"))
            self.assertTrue(pkg._path_allowed(name), name)
        # F1 consolidation adds the STS broker socket template.
        self.assertTrue(pkg._path_allowed(
            "infra/host-agent/systemd/bakata-host-agent-sts-broker.socket"
        ))


class PathRulesTests(unittest.TestCase):
    def test_only_named_broker_reference_json_files_are_allowed(self):
        for name in ("bakata-host-agent-broker.proposed.json",
                     "broker-base-signer.template.json"):
            with self.subTest(name=name):
                self.assertTrue(pkg._path_allowed("infra/host-agent/" + name))
                self.assertFalse(pkg._path_allowed("infra/host-agent/copy/" + name))
        self.assertFalse(pkg._path_allowed("infra/host-agent/owner-keys.json"))
        self.assertFalse(pkg._path_allowed("infra/host-agent/broker-base-signer.json"))

    def test_allowed_and_forbidden_paths(self):
        self.assertTrue(
            pkg._path_allowed("infra/host-agent/host_agent_sdk.py")
        )
        self.assertTrue(
            pkg._path_allowed(
                "infra/host-agent/systemd/bakata-host-agent@.service"
            )
        )
        self.assertTrue(
            pkg._path_allowed(
                "infra/host-agent/systemd/bakata-host-agent-sts-broker.socket"
            )
        )
        self.assertTrue(
            pkg._path_allowed(
                "infra/host-agent/systemd/bakata-host-agent@.timer"
            )
        )
        self.assertFalse(
            pkg._path_allowed("infra/host-agent/systemd/notes.txt")
        )
        self.assertFalse(
            pkg._path_allowed(
                "infra/host-agent/systemd/.hidden.service"
            )
        )
        self.assertFalse(pkg._path_allowed("scripts/backup_status.py"))
        self.assertFalse(pkg._path_allowed("infra/host-agent/.env"))
        self.assertFalse(
            pkg._path_allowed(
                "infra/host-agent/__pycache__/host_agent_sdk.pyc"
            )
        )
        self.assertFalse(
            pkg._path_allowed("infra/host-agent/secret.key")
        )
        self.assertFalse(pkg._path_allowed("../infra/host-agent/x.py"))
        self.assertFalse(pkg._path_allowed("/infra/host-agent/x.py"))


class ContainmentTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage-containment"

    def test_safe_join_rejects_redirect_without_creating_outside(self):
        staging = self.base / "staging-join"
        staging.mkdir()
        outside = self.base / "outside-join"
        outside.mkdir()
        redirect = staging / "infra"
        make_directory_redirect(self, redirect, outside)
        try:
            with self.assertRaises(pkg.PackageError):
                pkg._safe_join(
                    staging,
                    "infra/host-agent/host_agent_sdk.py",
                    create_parents=True,
                )
            self.assertEqual(list(outside.iterdir()), [])
            self.assertFalse((staging / "infra" / "host-agent").exists())
        finally:
            remove_directory_redirect(redirect)

    def test_install_and_rollback_reject_redirect_opt(self):
        self.destdir.mkdir()
        outside = self.base / "outside-opt"
        outside.mkdir()
        opt_link = self.destdir / "opt"
        make_directory_redirect(self, opt_link, outside)
        target_name = (
            f"bakata-host-agent-{self.commit[:12]}"
            f"-{self.report['package_sha256'][:12]}"
        )
        try:
            with self.assertRaises(pkg.PackageError):
                pkg.install_package(
                    self.output, self.manifest, self.destdir
                )
            self.assertEqual(list(outside.rglob("*")), [])
            with self.assertRaises(pkg.PackageError):
                pkg.rollback_install(
                    self.destdir, self.destdir / "opt" / target_name
                )
            self.assertEqual(list(outside.rglob("*")), [])
            self.assertFalse((outside / pkg.ROLLBACK_DIR_NAME).exists())
        finally:
            remove_directory_redirect(opt_link)

    def test_install_rejects_reparse_ancestor_of_destdir(self):
        real_parent = self.base / "real-parent"
        (real_parent / "stage").mkdir(parents=True)
        alias = self.base / "alias-parent"
        make_directory_redirect(self, alias, real_parent)
        try:
            with self.assertRaises(pkg.PackageError):
                pkg.install_package(
                    self.output, self.manifest, alias / "stage"
                )
            self.assertEqual(list((real_parent / "stage").iterdir()), [])
        finally:
            remove_directory_redirect(alias)


class InstallSha256Tests(PackageFixture):
    def test_install_accepts_expected_sha256_and_rejects_wrong(self):
        destdir = self.base / "stage-sha"
        wrong = (
            "0" if self.report["package_sha256"][0] != "0" else "1"
        ) + self.report["package_sha256"][1:]
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.install_package(
                self.output, self.manifest, destdir,
                expected_package_sha256=wrong,
            )
        self.assertEqual(str(caught.exception), "package-digest-mismatch")
        self.assertFalse(destdir.exists())
        result = pkg.install_package(
            self.output, self.manifest, destdir,
            expected_package_sha256=self.report["package_sha256"],
        )
        self.assertEqual(result["decision"], "installed-inert")

    def test_cli_install_sha256_option(self):
        destdir = self.base / "stage-cli-sha"
        wrong = (
            "1" if self.report["package_sha256"][0] != "1" else "0"
        ) + self.report["package_sha256"][1:]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = pkg.main([
                "install", "--artifact", str(self.output),
                "--manifest", str(self.manifest),
                "--destdir", str(destdir),
                "--sha256", wrong,
            ])
        self.assertEqual(code, 2)
        self.assertEqual(
            json.loads(buffer.getvalue())["reason"],
            "package-digest-mismatch",
        )
        self.assertFalse(destdir.exists())
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = pkg.main([
                "install", "--artifact", str(self.output),
                "--manifest", str(self.manifest),
                "--destdir", str(destdir),
                "--sha256", self.report["package_sha256"],
            ])
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(buffer.getvalue())["decision"], "installed-inert"
        )


class ChmodRaceTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage-race"

    def test_redirect_swap_between_rename_and_fchmod_rejected(self):
        victim = self.base / "victim"
        victim.mkdir()
        victim.chmod(0o700)
        (victim / "keep.txt").write_text("keep\n", encoding="utf-8")
        original_rename = os.rename
        target_name = (
            f"bakata-host-agent-{self.commit[:12]}"
            f"-{self.report['package_sha256'][:12]}"
        )
        target = self.destdir / "opt" / target_name
        redirected = {"done": False}

        def racing_rename(src, dst, *args, **kwargs):
            result = original_rename(src, dst, *args, **kwargs)
            shutil.rmtree(dst)
            make_directory_redirect(self, Path(dst), victim)
            redirected["done"] = True
            return result

        try:
            with mock.patch.object(pkg.os, "rename", racing_rename):
                with self.assertRaises(pkg.PackageError):
                    pkg.install_package(
                        self.output, self.manifest, self.destdir
                    )
            self.assertTrue(redirected["done"])
            self.assertTrue(victim.is_dir())
            self.assertEqual(
                (victim / "keep.txt").read_text(encoding="utf-8"),
                "keep\n",
            )
            if os.name == "posix":
                self.assertEqual(
                    stat.S_IMODE(victim.stat().st_mode), 0o700
                )
        finally:
            if redirected["done"]:
                remove_directory_redirect(target)


class RollbackTransactionTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage-rollback-tx"
        self.receipt = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        self.target = (
            self.destdir / "opt" / self.receipt["target_name"]
        )
        self.records_dir = (
            self.destdir / "opt" / pkg.ROLLBACK_DIR_NAME
        )

    def records(self):
        if not self.records_dir.exists():
            return []
        return sorted(self.records_dir.glob("*.json"))

    def test_failed_rmtree_leaves_reconcilable_started_record(self):
        original = shutil.rmtree
        calls = {"count": 0}

        def failing(path, *args, **kwargs):
            if Path(path) == self.target and calls["count"] == 0:
                calls["count"] += 1
                raise OSError("simulated crash")
            return original(path, *args, **kwargs)

        with mock.patch.object(pkg.shutil, "rmtree", side_effect=failing):
            with self.assertRaises(pkg.PackageError) as caught:
                pkg.rollback_install(self.destdir, self.target)
        self.assertIsInstance(caught.exception, pkg.PackageError)
        self.assertNotIsInstance(caught.exception, OSError)
        self.assertTrue(self.target.exists())
        records = self.records()
        self.assertEqual(len(records), 1)
        started = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(started["state"], "started")
        self.assertIsNone(started["completed_at"])

        retry = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(retry["decision"], "rolled-back")
        self.assertFalse(self.target.exists())
        records = self.records()
        self.assertEqual(len(records), 1)
        completed = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["target_name"], self.receipt["target_name"])
        self.assertIsNotNone(completed["completed_at"])

    def test_partial_rmtree_failure_reconciles(self):
        sdk = self.target / "infra/host-agent/host_agent_sdk.py"
        original = shutil.rmtree

        def partial(path, *args, **kwargs):
            if Path(path) == self.target:
                sdk.unlink()
                raise OSError("partial crash")
            return original(path, *args, **kwargs)

        with mock.patch.object(pkg.shutil, "rmtree", side_effect=partial):
            with self.assertRaises(pkg.PackageError):
                pkg.rollback_install(self.destdir, self.target)
        self.assertFalse(sdk.exists())
        self.assertTrue(self.target.exists())
        self.assertEqual(len(self.records()), 1)
        retry = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(retry["decision"], "rolled-back")
        self.assertFalse(self.target.exists())
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(
            json.loads(records[0].read_text(encoding="utf-8"))["state"],
            "completed",
        )

    def test_crash_after_delete_before_completed_reconciles(self):
        original_replace = pkg._replace_rollback_record
        calls = {"count": 0}

        def failing_replace(path, record):
            if calls["count"] == 0:
                calls["count"] += 1
                raise pkg.PackageError("rollback-record-failed")
            return original_replace(path, record)

        with mock.patch.object(
            pkg, "_replace_rollback_record", side_effect=failing_replace
        ):
            with self.assertRaises(pkg.PackageError):
                pkg.rollback_install(self.destdir, self.target)
        self.assertFalse(self.target.exists())
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(
            json.loads(records[0].read_text(encoding="utf-8"))["state"],
            "started",
        )
        retry = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(retry["decision"], "rolled-back")
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(
            json.loads(records[0].read_text(encoding="utf-8"))["state"],
            "completed",
        )

    def test_completed_rollback_retry_is_idempotent(self):
        first = pkg.rollback_install(self.destdir, self.target)
        second = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(second["decision"], "rolled-back")
        self.assertEqual(second["record"], first["record"])
        self.assertTrue(second["reconciled"])
        self.assertEqual(len(self.records()), 1)

    def test_concurrent_rollbacks_serialize_with_one_record(self):
        original = shutil.rmtree
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def slow(path, *args, **kwargs):
            if Path(path) == self.target:
                time.sleep(0.15)
            return original(path, *args, **kwargs)

        def worker():
            barrier.wait(timeout=5)
            try:
                results.append(
                    pkg.rollback_install(self.destdir, self.target)
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(pkg.shutil, "rmtree", side_effect=slow):
            threads = [
                threading.Thread(target=worker) for _ in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
        self.assertFalse(
            any(isinstance(exc, FileNotFoundError) for exc in errors)
        )
        self.assertTrue(
            all(isinstance(exc, pkg.PackageError) for exc in errors)
        )
        self.assertGreaterEqual(len(results), 1)
        self.assertEqual(len(results) + len(errors), 2)
        records = self.records()
        self.assertEqual(len(records), 1)
        record = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "completed")
        self.assertFalse(self.target.exists())

    def test_two_processes_with_history_return_current_completed_record(self):
        target_name = self.receipt["target_name"]

        class FutureDatetime(pkg.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(9999, 12, 31, 23, 59, 59, tzinfo=tz)

        # Give the historical rollback a far-future stamp so its filename
        # sorts after the new one (the ordering inversion observed with
        # distinct Windows PIDs) while the durable pointer keeps the real
        # operation order.
        with mock.patch.object(pkg, "datetime", FutureDatetime):
            first = pkg.rollback_install(self.destdir, self.target)
        old_record = Path(first["record"])
        self.assertIn(".99991231T235959Z-", old_record.name)

        # Keep a decoy inode so the reinstall usually gets a new identity;
        # if the filesystem reuses it, normalize the historical record so
        # the identity selection stays deterministic.
        opt_dir = self.destdir / "opt"
        (opt_dir / ".inode-decoy").mkdir()
        second = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        self.assertEqual(second["target_name"], target_name)
        second_stat = self.target.lstat()
        second_id = (int(second_stat.st_dev), int(second_stat.st_ino))
        old_data = json.loads(old_record.read_text(encoding="utf-8"))
        old_id = (int(old_data["target_dev"]), int(old_data["target_ino"]))
        if old_id == second_id:
            old_data["target_ino"] = int(old_data["target_ino"]) + (1 << 62)
            old_record.write_bytes(pkg._canonical(old_data))
            old_id = (int(old_data["target_dev"]), int(old_data["target_ino"]))
        self.assertNotEqual(old_id, second_id)

        worker = self.base / "rollback-worker.py"
        worker.write_text(ROLLBACK_WORKER, encoding="utf-8")
        gate = self.base / "rollback-gate"
        gate.mkdir()
        env = dict(os.environ, F2_SLOW_ROLLBACK="1")
        processes = [
            subprocess.Popen(
                [
                    sys.executable, str(worker), str(ROOT / "scripts"),
                    str(gate), str(self.destdir), str(self.target),
                    f"w{index}",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, env=env,
            )
            for index in range(2)
        ]
        try:
            deadline = time.monotonic() + 20
            while not all(
                (gate / f"w{index}.ready").exists() for index in range(2)
            ):
                if time.monotonic() > deadline:
                    self.fail("rollback workers did not become ready")
                if any(process.poll() is not None for process in processes):
                    break
                time.sleep(0.01)
            (gate / "go").write_text("go", encoding="ascii")
            outcomes = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=60)
                outcomes.append((process.returncode, stdout, stderr))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        self.assertEqual([item[0] for item in outcomes], [0, 0], outcomes)
        payloads = [
            json.loads(item[1].strip().splitlines()[-1])
            for item in outcomes
        ]
        self.assertEqual(
            {payload["decision"] for payload in payloads},
            {"rolled-back"},
        )
        selected = {payload["record"] for payload in payloads}
        self.assertEqual(len(selected), 1, payloads)
        current = Path(selected.pop())
        self.assertNotEqual(current, old_record)
        reconciled = [payload["reconciled"] for payload in payloads]
        self.assertEqual(reconciled.count(False), 1, payloads)
        self.assertEqual(reconciled.count(True), 1, payloads)
        retry = pkg.rollback_install(self.destdir, self.target)
        self.assertEqual(retry["record"], str(current))
        self.assertTrue(retry["reconciled"])
        self.assertFalse(self.target.exists())
        history = self.records()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[-1], old_record)
        self.assertEqual(
            [
                json.loads(path.read_text(encoding="utf-8"))["state"]
                for path in history
            ],
            ["completed", "completed"],
        )
        current_data = json.loads(current.read_text(encoding="utf-8"))
        self.assertEqual(
            (
                int(current_data["target_dev"]),
                int(current_data["target_ino"]),
            ),
            second_id,
        )

    def _write_completed_fixture_record(self, target_dev, target_ino):
        record = {
            "schema": pkg.ROLLBACK_RECORD_SCHEMA,
            "state": "completed",
            "target_name": self.receipt["target_name"],
            "source_commit": self.receipt["source_commit"],
            "package_sha256": self.receipt["package_sha256"],
            "manifest_sha256": self.receipt["manifest_sha256"],
            "file_count": self.receipt["file_count"],
            "started_at": "2026-01-01T00:00:00Z",
            "completed_at": "2026-01-01T00:00:01Z",
            "link_removed": False,
            "target_dev": int(target_dev),
            "target_ino": int(target_ino),
        }
        self.records_dir.mkdir(parents=True, exist_ok=True)
        return pkg._write_rollback_record(
            self.records_dir, self.receipt["target_name"], record
        )

    def _rollback_hiding_target_after_entry(self):
        original = pkg._stat_direct
        target_name = self.receipt["target_name"]
        seen = {"target": 0}

        def hidden(opt_fd, path, name):
            if name == target_name and Path(path) == self.target:
                seen["target"] += 1
                if seen["target"] == 2:
                    return None
            return original(opt_fd, path, name)

        with mock.patch.object(pkg, "_stat_direct", side_effect=hidden):
            return pkg.rollback_install(self.destdir, self.target)

    def test_retry_with_captured_identity_selects_exact_record(self):
        st = self.target.lstat()
        expected = self._write_completed_fixture_record(
            int(st.st_dev), int(st.st_ino)
        )
        result = self._rollback_hiding_target_after_entry()
        self.assertEqual(result["decision"], "rolled-back")
        self.assertEqual(result["record"], str(expected))
        self.assertTrue(result["reconciled"])

    def test_retry_with_ambiguous_identity_fails_closed(self):
        st = self.target.lstat()
        for _ in range(2):
            self._write_completed_fixture_record(
                int(st.st_dev), int(st.st_ino)
            )
        with self.assertRaises(pkg.PackageError) as caught:
            self._rollback_hiding_target_after_entry()
        self.assertEqual(str(caught.exception), "rollback-record-invalid")
        self.assertTrue(self.target.exists())

    def test_retry_with_missing_identity_fails_closed(self):
        st = self.target.lstat()
        self._write_completed_fixture_record(
            int(st.st_dev), int(st.st_ino) + 1
        )
        with self.assertRaises(pkg.PackageError) as caught:
            self._rollback_hiding_target_after_entry()
        self.assertEqual(str(caught.exception), "rollback-record-invalid")
        self.assertTrue(self.target.exists())

    def test_link_kept_on_delete_failure_and_removed_on_retry(self):
        symlink_probe(self, self.base)
        link = self.destdir / "opt" / pkg.LINK_NAME
        os.symlink(
            str(self.target), str(link), target_is_directory=True
        )
        original = shutil.rmtree
        calls = {"count": 0}

        def failing(path, *args, **kwargs):
            if Path(path) == self.target and calls["count"] == 0:
                calls["count"] += 1
                raise OSError("simulated crash")
            return original(path, *args, **kwargs)

        with mock.patch.object(pkg.shutil, "rmtree", side_effect=failing):
            with self.assertRaises(pkg.PackageError):
                pkg.rollback_install(self.destdir, self.target)
        self.assertTrue(link.is_symlink())
        retry = pkg.rollback_install(self.destdir, self.target)
        self.assertTrue(retry["link_removed"])
        self.assertFalse(link.exists() or link.is_symlink())
        self.assertEqual(len(self.records()), 1)


class DirectoryModeTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage-modes"

    @unittest.skipUnless(
        os.name == "posix", "POSIX permission bits are required"
    )
    def test_umask_077_modes_are_deterministic(self):
        previous = os.umask(0o077)
        try:
            receipt = pkg.install_package(
                self.output, self.manifest, self.destdir
            )
        finally:
            os.umask(previous)
        target = self.destdir / "opt" / receipt["target_name"]
        directories = [
            self.destdir,
            self.destdir / "opt",
            target,
            target / "infra",
            target / "infra/host-agent",
            target / "infra/host-agent/systemd",
        ]
        for directory in directories:
            self.assertEqual(
                stat.S_IMODE(directory.stat().st_mode), 0o755, str(directory)
            )
        for relative in FIXTURE_FILES:
            installed = target / relative
            self.assertEqual(
                stat.S_IMODE(installed.stat().st_mode), 0o644, relative
            )
        self.assertEqual(
            stat.S_IMODE(
                (target / pkg.INSTALL_RECEIPT_NAME).stat().st_mode
            ),
            0o600,
        )

    @unittest.skipUnless(
        os.name == "posix", "POSIX permission bits are required"
    )
    def test_world_writable_destdir_and_opt_rejected(self):
        bad = self.base / "world-stage"
        bad.mkdir()
        bad.chmod(0o777)
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.install_package(self.output, self.manifest, bad)
        self.assertEqual(str(caught.exception), "unsafe-destdir")
        self.assertFalse((bad / "opt").exists())

        bad_opt = self.base / "world-opt-stage"
        (bad_opt / "opt").mkdir(parents=True)
        bad_opt.chmod(0o755)
        (bad_opt / "opt").chmod(0o777)
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.install_package(self.output, self.manifest, bad_opt)
        self.assertEqual(str(caught.exception), "unsafe-destdir")
        self.assertFalse(any(
            name.startswith("bakata-host-agent-")
            for name in (bad_opt / "opt").iterdir()
        ))


class InformativeHardeningTests(PackageFixture):
    def setUp(self):
        super().setUp()
        self.destdir = self.base / "stage-hardening"

    def test_collect_rejects_oversized_blob_before_cat_file(self):
        original_git = pkg._git
        calls = []

        def recording_git(root, *args, timeout=60):
            if args and args[0] == "cat-file":
                calls.append(args)
            return original_git(root, *args, timeout=timeout)

        with mock.patch.object(pkg, "MAX_FILE_BYTES", 4), mock.patch.object(
            pkg, "_git", side_effect=recording_git
        ):
            with self.assertRaises(pkg.PackageError) as caught:
                pkg._collect(self.repo, self.commit)
        self.assertEqual(str(caught.exception), "source-size-limit")
        self.assertEqual(calls, [])

    def test_deprecated_reserved_device_names_rejected(self):
        for name in (
            "infra/host-agent/COM¹.py",
            "infra/host-agent/CONIN$.py",
            "infra/host-agent/CLOCK$.md",
        ):
            with self.subTest(name=name):
                self.assertFalse(pkg._path_allowed(name), name)

    def test_deeply_nested_manifest_json_raises_package_error(self):
        destination = self.base / "outside" / "deep-manifest.zip"
        deep = (b"[" * 20000) + b"0" + (b"]" * 20000) + b"\n"
        with zipfile.ZipFile(
            destination, "w", compression=zipfile.ZIP_STORED
        ) as archive:
            archive.comment = b""
            info = zipfile.ZipInfo(pkg.MANIFEST_NAME, pkg.FIXED_DATE_TIME)
            info.create_system = 3
            info.create_version = 20
            info.extract_version = 20
            info.flag_bits = 0
            info.volume = 0
            info.internal_attr = 0
            info.extra = b""
            info.comment = b""
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = (
                stat.S_IFREG | 0o644
            ) << 16
            archive.writestr(info, deep)
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.verify_package(destination)
        self.assertEqual(str(caught.exception), "manifest-json-invalid")

    def test_orphan_staging_is_cleaned_idempotently(self):
        opt_dir = self.destdir / "opt"
        opt_dir.mkdir(parents=True)
        orphan = opt_dir / ".bakata-host-agent-install-orphan1"
        orphan.mkdir()
        (orphan / "stale").write_text("stale\n", encoding="utf-8")
        receipt = pkg.install_package(
            self.output, self.manifest, self.destdir
        )
        self.assertEqual(receipt["decision"], "installed-inert")
        self.assertFalse(orphan.exists())
        orphan2 = opt_dir / ".bakata-host-agent-install-orphan2"
        orphan2.mkdir()
        with self.assertRaises(pkg.PackageError) as caught:
            pkg.install_package(self.output, self.manifest, self.destdir)
        self.assertEqual(str(caught.exception), "install-target-exists")
        self.assertFalse(orphan2.exists())

    def test_concurrent_installs_serialize_without_orphan_staging(self):
        original_extract = pkg._extract
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def slow_extract(*args, **kwargs):
            time.sleep(0.1)
            return original_extract(*args, **kwargs)

        def worker():
            barrier.wait(timeout=5)
            try:
                results.append(
                    pkg.install_package(
                        self.output, self.manifest, self.destdir
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(
            pkg, "_extract", side_effect=slow_extract
        ):
            threads = [
                threading.Thread(target=worker) for _ in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], pkg.PackageError)
        self.assertEqual(
            str(errors[0]), "install-target-exists"
        )
        opt_dir = self.destdir / "opt"
        orphan_names = [
            entry.name for entry in opt_dir.iterdir()
            if entry.name.startswith(".bakata-host-agent-install-")
        ]
        self.assertEqual(orphan_names, [])
        target = opt_dir / results[0]["target_name"]
        self.assertTrue(
            (target / "infra/host-agent/host_agent_sdk.py").is_file()
        )


class RunbookContractTests(unittest.TestCase):
    def test_section_2_8_states_integrity_vs_authenticity(self):
        text = (
            ROOT / "docs" / "host-agent-operations-runbook.md"
        ).read_text(encoding="utf-8")
        section = text.split("### 2.8", 1)[1].split("## 3.", 1)[0]
        self.assertIn("integridad", section)
        self.assertIn("autenticidad", section)
        self.assertIn("--sha256", section)
        self.assertIn("install", section)
        self.assertIn("unsafe-destdir", section)
        self.assertIn("started", section)
        self.assertIn("completed", section)


if __name__ == "__main__":
    unittest.main()
