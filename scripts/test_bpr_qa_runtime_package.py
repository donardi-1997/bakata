from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from bpr_qa_artifact import REQUIRED, build
from bpr_qa_docker_switch import tree_digest
from bpr_qa_docker_rehearsal import RehearsalError, _stage_authenticated_candidate
from bpr_qa_runtime_package import stage_verified_release_tree


class BprQaRuntimePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("fixture:" + name + "\n").encode("ascii"))
        self.commit()
        self.source_commit = self.git("rev-parse", "HEAD")
        self.artifact = self.root / "verified-release.zip"
        self.artifact_report = build(self.repo, self.artifact, self.source_commit)

        self.base = self.root / "base-runtime"
        (self.base / "plugins" / "woocommerce").mkdir(parents=True)
        (self.base / "mu-plugins").mkdir(parents=True)
        (self.base / "plugins" / "woocommerce" / "woocommerce.php").write_bytes(
            b"<?php // pinned WooCommerce fixture\n"
        )
        (self.base / "mu-plugins" / "qa-guard.php").write_bytes(
            b"<?php // isolated QA guard fixture\n"
        )
        self.base_sha256 = tree_digest(self.base)

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def stage(
        self,
        *,
        output=None,
        artifact=None,
        artifact_sha256=None,
        fixture_marker="candidate",
    ):
        return stage_verified_release_tree(
            self.base,
            output or self.root / "runtime",
            artifact or self.artifact,
            artifact_sha256 or self.artifact_report["artifact_sha256"],
            self.source_commit,
            expected_base_tree_sha256=self.base_sha256,
            fixture_marker=fixture_marker,
        )

    def test_exact_verified_artifact_is_assembled_with_preserved_base(self):
        before_base = tree_digest(self.base)
        report = self.stage()
        output = self.root / "runtime"

        self.assertEqual(report["schema"], "bakata-qa-disposable-runtime-v1")
        self.assertEqual(
            report["artifact_sha256"], self.artifact_report["artifact_sha256"]
        )
        self.assertEqual(report["base_components_tree_sha256"], before_base)
        self.assertEqual(report["runtime_tree_sha256"], tree_digest(output))
        self.assertFalse(report["deployment_authorized"])
        self.assertFalse(report["deployment_performed"])
        self.assertEqual(
            (output / "themes" / "bakata" / "style.css").read_bytes(),
            ("fixture:wp-content/themes/bakata/style.css\n").encode("ascii"),
        )
        self.assertEqual(
            (output / "plugins" / "bakata-core" / "bakata-core.php").read_bytes(),
            ("fixture:wp-content/plugins/bakata-core/bakata-core.php\n").encode("ascii"),
        )
        self.assertEqual(
            (output / "plugins" / "woocommerce" / "woocommerce.php").read_bytes(),
            (self.base / "plugins" / "woocommerce" / "woocommerce.php").read_bytes(),
        )
        self.assertEqual(
            (output / "mu-plugins" / "qa-guard.php").read_bytes(),
            (self.base / "mu-plugins" / "qa-guard.php").read_bytes(),
        )
        self.assertEqual(
            (output / "themes" / "bakata" / "cd-switch-fixture.txt").read_bytes(),
            b"candidate\n",
        )
        self.assertEqual(tree_digest(self.base), before_base)

    def test_current_checkout_artifact_stages_without_worktree_overlay(self):
        repository = Path(__file__).resolve().parents[1]
        source_commit = self.git_repo(repository, "rev-parse", "HEAD")
        artifact = self.root / "checkout-release.zip"
        artifact_report = build(repository, artifact, source_commit)
        output = self.root / "checkout-runtime"

        report = stage_verified_release_tree(
            self.base,
            output,
            artifact,
            artifact_report["artifact_sha256"],
            source_commit,
            expected_base_tree_sha256=self.base_sha256,
            fixture_marker="candidate",
        )

        self.assertEqual(report["source_commit"], source_commit)
        self.assertEqual(report["artifact_sha256"], artifact_report["artifact_sha256"])
        self.assertEqual(report["runtime_tree_sha256"], tree_digest(output))
        self.assertTrue(
            (output / "plugins" / "bakata-core" / "bakata-core.php").is_file()
        )
        self.assertFalse(report["deployment_performed"])

    @staticmethod
    def git_repo(repository, *args):
        result = subprocess.run(
            ["git", "-C", str(repository), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    def test_corrupt_or_wrong_artifact_digest_fails_before_output(self):
        bad = self.root / "corrupt.zip"
        bad.write_bytes(self.artifact.read_bytes() + b"tampered")

        with self.assertRaisesRegex(ValueError, "artifact-digest-or-size-mismatch"):
            self.stage(artifact=bad)
        self.assertFalse((self.root / "runtime").exists())

    def test_authenticated_candidate_is_staged_byte_for_byte_and_reverified(self):
        exact_bytes = self.artifact.read_bytes()
        destination = self.root / "authenticated-candidate.zip"
        report, contents = _stage_authenticated_candidate(
            destination,
            exact_bytes,
            self.artifact_report["artifact_sha256"],
            self.source_commit,
        )

        self.assertEqual(destination.read_bytes(), exact_bytes)
        self.assertEqual(report["artifact_sha256"], self.artifact_report["artifact_sha256"])
        self.assertEqual(
            contents["wp-content/themes/bakata/style.css"],
            ("fixture:wp-content/themes/bakata/style.css\n").encode("ascii"),
        )
        self.assertEqual(destination.stat().st_mode & 0o222, 0)

    def test_authenticated_candidate_corruption_fails_before_write(self):
        destination = self.root / "corrupt-candidate.zip"
        with self.assertRaisesRegex(
            RehearsalError, "candidate-artifact-digest-mismatch"
        ):
            _stage_authenticated_candidate(
                destination,
                self.artifact.read_bytes() + b"tamper",
                self.artifact_report["artifact_sha256"],
                self.source_commit,
            )
        self.assertFalse(destination.exists())

    def test_base_digest_mismatch_and_missing_components_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "base-tree-digest-mismatch"):
            stage_verified_release_tree(
                self.base,
                self.root / "runtime",
                self.artifact,
                self.artifact_report["artifact_sha256"],
                self.source_commit,
                expected_base_tree_sha256="0" * 64,
                fixture_marker="candidate",
            )
        self.assertFalse((self.root / "runtime").exists())

        shutil.rmtree(self.base / "mu-plugins")
        (self.base / "mu-plugins").mkdir()
        with self.assertRaisesRegex(ValueError, "base-runtime-component-missing"):
            stage_verified_release_tree(
                self.base,
                self.root / "runtime",
                self.artifact,
                self.artifact_report["artifact_sha256"],
                self.source_commit,
                expected_base_tree_sha256=tree_digest(self.base),
                fixture_marker="candidate",
            )

    def test_base_paths_outside_dependency_allowlist_are_rejected(self):
        (self.base / "etc").mkdir()
        (self.base / "etc" / "config.php").write_bytes(b"must not be packaged")
        with self.assertRaisesRegex(ValueError, "base-tree-path-out-of-scope"):
            self.stage()
        self.assertFalse((self.root / "runtime").exists())

    def test_woocommerce_asset_names_with_safe_special_characters_are_preserved(self):
        special = self.base / "plugins" / "woocommerce" / "assets" / "@woocommerce"
        special.mkdir(parents=True)
        asset = special / "Inter-VariableFont_slnt,wght.woff2"
        asset.write_bytes(b"synthetic pinned font")
        self.base_sha256 = tree_digest(self.base)

        report = self.stage()

        self.assertEqual(
            (self.root / "runtime" / "plugins" / "woocommerce" / "assets"
             / "@woocommerce" / "Inter-VariableFont_slnt,wght.woff2").read_bytes(),
            b"synthetic pinned font",
        )
        self.assertEqual(report["base_components_tree_sha256"], self.base_sha256)

    def test_existing_destination_is_never_overwritten(self):
        destination = self.root / "runtime"
        destination.mkdir()
        sentinel = destination / "keep.txt"
        sentinel.write_text("operator fixture", encoding="ascii")

        with self.assertRaisesRegex(ValueError, "runtime-output-invalid"):
            self.stage(output=destination)
        self.assertEqual(sentinel.read_text(encoding="ascii"), "operator fixture")

    def test_bad_marker_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "fixture-marker-invalid"):
            self.stage(fixture_marker="live")

    def test_symlinked_base_is_rejected(self):
        alias = self.base / "mu-plugins" / "alias.php"
        try:
            alias.symlink_to(self.base / "plugins" / "woocommerce" / "woocommerce.php")
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        with self.assertRaisesRegex(ValueError, "base-tree-symlink"):
            self.stage()


if __name__ == "__main__":
    unittest.main()
