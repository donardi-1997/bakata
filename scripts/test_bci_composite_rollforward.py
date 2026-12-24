"""Offline rollforward: preserve only pinned, verified runtime layers."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bakata_candidate_runtime_layer import MP_PATH, verify_runtime_release
from bakata_prod_upstream import AUXILIARY_MANIFEST_SHA256 as AUX
from bakata_release_mounts import _unseal
from bpr_qa_artifact import REQUIRED, build, canonical
from build_technical_window_release import write_release
from bakata_composite_rollforward import stage_rollforward


def digest(data):
    return hashlib.sha256(data).hexdigest()


@unittest.skipUnless(os.name == "posix", "POSIX immutable release custody")
class RollforwardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.stage = self.root / "bakata-release-stage-rollforward"
        self.stage.mkdir(mode=0o700)
        self.addCleanup(_unseal, self.stage)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"new first party")
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        self.commit = self.git("rev-parse", "HEAD")
        self.archive = self.root / "bpr.zip"
        self.bpr_digest = build(self.repo, self.archive, self.commit)["artifact_sha256"]
        self.font = "inter.woff2"
        self.font_path = "wp-content/themes/bakata/assets/fonts/" + self.font
        self.vendor_path = MP_PATH + "woocommerce-mercadopago.php"
        self.old_only = "wp-content/plugins/bakata-core/removed.php"
        self.old = {name: b"old first party" for name in REQUIRED}
        self.old.update({self.font_path: b"font bytes", self.vendor_path: b"vendor bytes",
                         self.old_only: b"remove me"})
        self.pin_fonts = patch("bakata_composite_rollforward.FONTS",
                               {self.font: digest(self.old[self.font_path])})
        self.pin_fonts.start()
        self.addCleanup(self.pin_fonts.stop)
        self.previous, self.previous_digest = self.baseline(self.old)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def baseline(self, files):
        commit = "a" * 40
        manifest = canonical({"schema": "bakata-composite-runtime-v1",
                              "source_commit": commit, "bpr_artifact_sha256": "b" * 64,
                              "auxiliary_manifest_sha256": AUX,
                              "files": [{"path": name, "bytes": len(raw), "sha256": digest(raw)}
                                        for name, raw in sorted(files.items())]})
        identity = digest(manifest)
        dest = self.stage / (commit + "-" + identity)
        write_release(dest, files, manifest)
        return dest, identity

    def roll(self, **kwargs):
        return stage_rollforward(**{**dict(previous=self.previous,
                                            previous_digest=self.previous_digest,
                                            artifact=self.archive,
                                            artifact_digest=self.bpr_digest,
                                            commit=self.commit,
                                            stage_root=self.stage), **kwargs})

    def test_exact_replacement_and_preservation(self):
        receipt = self.roll()
        target = self.stage / receipt["release_name"]
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["deployment_performed"])
        self.assertEqual(receipt["runtime_sha256"], verify_runtime_release(target)["manifest_sha256"])
        self.assertEqual(receipt["inherited_vendor_file_count"], 1)
        self.assertEqual(receipt["inherited_font_count"], 1)
        self.assertEqual((target / self.vendor_path).read_bytes(), b"vendor bytes")
        self.assertEqual((target / self.font_path).read_bytes(), b"font bytes")
        self.assertFalse((target / self.old_only).exists())
        self.assertTrue((self.previous / self.old_only).exists())
        for name in REQUIRED:
            self.assertEqual((target / name).read_bytes(), b"new first party")
            self.assertEqual((self.previous / name).read_bytes(), b"old first party")
        self.assertEqual(receipt, self.roll())

    def test_pins_and_source_identity_fail_closed(self):
        for overrides in ({"previous_digest": "0" * 64},
                          {"artifact_digest": "0" * 64},
                          {"commit": "a" * 40},
                          {"stage_root": self.root}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.roll(**overrides)

    def test_drift_and_unexpected_layers_fail_closed(self):
        path = self.previous / self.vendor_path
        path.chmod(0o644)
        path.write_bytes(b"changed vendor")
        path.chmod(0o444)
        with self.assertRaises(ValueError):
            self.roll()
        files = {**self.old, "wp-content/plugins/unreviewed/plugin.php": b"extra"}
        other, pin = self.baseline(files)
        with self.assertRaises(ValueError):
            self.roll(previous=other, previous_digest=pin)

    def test_missing_vendor_and_wrong_font_fail_closed(self):
        files = dict(self.old)
        del files[self.vendor_path]
        other, pin = self.baseline(files)
        with self.assertRaises(ValueError):
            self.roll(previous=other, previous_digest=pin)
        files = {**self.old, self.font_path: b"unreviewed font"}
        other, pin = self.baseline(files)
        with self.assertRaises(ValueError):
            self.roll(previous=other, previous_digest=pin)

    def test_existing_stage_drift_rejected(self):
        receipt = self.roll()
        path = self.stage / receipt["release_name"] / self.vendor_path
        path.chmod(0o644)
        path.write_bytes(b"wrong")
        path.chmod(0o444)
        with self.assertRaises(ValueError):
            self.roll()


if __name__ == "__main__":
    unittest.main()
