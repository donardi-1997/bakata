import hashlib
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
import zipfile

from bpr_qa_artifact import REQUIRED, MANIFEST, build, inspect
from bpr_qa_stage import stage_consolidated


class BprQaArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n")
        (self.repo / ".env").write_text("not-in-artifact")
        self.commit = self.save()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def save(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_reproducible_commit_bound_no_worktree_or_env(self):
        first = self.root / "first.zip"
        a = build(self.repo, first, self.commit)
        (self.repo / sorted(REQUIRED)[0]).write_text("dirty")
        second = self.root / "second.zip"
        b = build(self.repo, second, self.commit)
        self.assertEqual(a, b)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(set(archive.namelist()), REQUIRED | {MANIFEST})
            self.assertEqual(archive.read(sorted(REQUIRED)[0]), b"fixture\n")
        self.assertFalse(a["deployment_authorized"])
        self.assertEqual(inspect(first, a["artifact_sha256"], self.commit), a)

    def test_actual_checkout_artifact(self):
        # Retain the exact-commit package check inside the existing BPR suite.
        root = Path(__file__).resolve().parents[1]
        commit = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                check=True, capture_output=True, text=True).stdout.strip()
        target = self.root / "actual.zip"
        report = build(root, target, commit)
        self.assertEqual(report, inspect(target, report["artifact_sha256"], commit))
        self.assertGreaterEqual(report["files"], len(REQUIRED))
        # These files must be present in the exact release, not a mutable overlay.
        with zipfile.ZipFile(target) as archive:
            for name in ("SessionCatalogPilot.php", "SessionCatalogRelease.php"):
                member = "wp-content/plugins/bakata-core/src/Intelligence/" + name
                expected = subprocess.run(["git", "-C", str(root), "show", commit + ":" + member],
                                          check=True, capture_output=True).stdout
                self.assertEqual(archive.read(member), expected)
            bootstrap = archive.read("wp-content/plugins/bakata-core/bakata-core.php")
            self.assertIn(b"SessionCatalogRelease::register()", bootstrap)
            for name in ("src/Commerce/bakata-private-dropi-media.php",
                         "src/Commerce/bakata-private-dropi-media-admin.php",
                         "assets/js/private-dropi-media.js"):
                member = "wp-content/plugins/bakata-core/" + name
                expected = subprocess.run(["git", "-C", str(root), "show", commit + ":" + member],
                                          check=True, capture_output=True).stdout
                self.assertEqual(archive.read(member), expected)
                if name.endswith(".php"):
                    self.assertIn(name.encode(), bootstrap)
            self.assertFalse(any("catalog-authorization" in name or "catalog-split-recovery" in name
                                 or "catalog-legacy-recovery" in name or "catalog-deferred-completion" in name
                                 for name in archive.namelist()))
        scratch = self.root / "bakata-stage-actual"
        scratch.mkdir(mode=0o700)
        staged = stage_consolidated(scratch, target, report["artifact_sha256"], commit, root)
        self.assertEqual(staged["overlay_reference_commit"], commit)
        self.assertEqual(staged["overlay_files"], 8)
        self.assertFalse(staged["deployment_authorized"])
        self.assertFalse(staged["active_service_rollback_proven"])

    def test_wrong_hash_commit_and_overwrite(self):
        path = self.root / "release.zip"
        result = build(self.repo, path, self.commit)
        with self.assertRaises(ValueError):
            inspect(path, "0" * 64, self.commit)
        with self.assertRaises(ValueError):
            inspect(path, result["artifact_sha256"], "0" * 40)
        with self.assertRaises(ValueError):
            build(self.repo, path, self.commit)

    def test_forbidden_source_and_symlink(self):
        path = self.repo / "wp-content/plugins/bakata-core/.env"
        path.write_text("fixture")
        commit = self.save()
        with self.assertRaises(ValueError):
            build(self.repo, self.root / "bad.zip", commit)
        path.unlink()
        path = path.with_name("alias.php")
        path.symlink_to("bakata-core.php")
        commit = self.save()
        with self.assertRaises(ValueError):
            build(self.repo, self.root / "bad2.zip", commit)

    def test_forged_archive_with_new_outer_digest_fails(self):
        path = self.root / "release.zip"
        build(self.repo, path, self.commit)
        with zipfile.ZipFile(path) as archive:
            members = [(info, archive.read(info)) for info in archive.infolist()]
        changed = self.root / "changed.zip"
        with zipfile.ZipFile(changed, "w") as archive:
            for info, data in members:
                archive.writestr(info, b"changed" if info.filename in REQUIRED else data)
        with self.assertRaises(ValueError):
            inspect(changed, hashlib.sha256(changed.read_bytes()).hexdigest(), self.commit)

    def test_traversal_archive_rejected(self):
        path = self.root / "bad.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name in (*REQUIRED, MANIFEST, "../escape.php"):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o444) << 16
                archive.writestr(info, b"fixture")
        with self.assertRaises(ValueError):
            inspect(path, hashlib.sha256(path.read_bytes()).hexdigest(), self.commit)


if __name__ == "__main__":
    unittest.main()
