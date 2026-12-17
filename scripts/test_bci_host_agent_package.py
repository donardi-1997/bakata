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
import unittest
import zipfile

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
        "infra/host-agent/con.py",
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


class PathRulesTests(unittest.TestCase):
    def test_allowed_and_forbidden_paths(self):
        self.assertTrue(
            pkg._path_allowed("infra/host-agent/host_agent_sdk.py")
        )
        self.assertTrue(
            pkg._path_allowed(
                "infra/host-agent/systemd/bakata-host-agent@.service"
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


if __name__ == "__main__":
    unittest.main()
