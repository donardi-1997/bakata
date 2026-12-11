"""Regression: a git checkout update cannot alter a staged release."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from bpr_qa_artifact import REQUIRED, build
from bakata_release_mounts import stage, mount_override, MOUNTS


@unittest.skipUnless(os.name == "posix", "POSIX immutable staging contract")
class ImmutableReleaseMountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.scratch = self.root / "bakata-release-stage-fixture"
        self.scratch.mkdir(mode=0o700)
        self.addCleanup(self.unseal)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"original")
        self.commit = self.save()
        self.zip = self.root / "store.zip"
        self.report = build(self.repo, self.zip, self.commit)
        self.sha = self.report["artifact_sha256"]

    def unseal(self):
        for folder, _, _ in os.walk(self.scratch):
            Path(folder).chmod(0o700)

    def git(self, *args):
        return subprocess.run(["git","-C",str(self.repo),*args],
                              check=True,capture_output=True,text=True).stdout.strip()

    def save(self):
        self.git("add","-A")
        self.git("commit","-qm","fixture")
        return self.git("rev-parse","HEAD")

    def test_checkout_independence_and_concrete_mounts(self):
        receipt = stage(self.scratch,self.zip,self.sha,self.commit)
        old = self.scratch / receipt["release_id"]
        override = mount_override(self.scratch,self.zip,self.sha,self.commit)
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["deployment_performed"])
        self.assertEqual(set(override["services"]),{"wordpress","cli"})
        for service in override["services"].values():
            self.assertEqual(len(service["volumes"]),2)
            for mount, relative in zip(service["volumes"], MOUNTS, strict=True):
                self.assertEqual(mount["source"],str(old/relative))
                self.assertEqual(mount["target"],"/var/www/html/"+relative)
                self.assertTrue(mount["read_only"])
                self.assertFalse(mount["bind"]["create_host_path"])
        for name in REQUIRED:
            (self.repo/name).write_bytes(b"new version")
        newer = self.save()
        new_zip = self.root/"new.zip"
        new_sha = build(self.repo,new_zip,newer)["artifact_sha256"]
        next_release = stage(self.scratch,new_zip,new_sha,newer)
        self.assertNotEqual(receipt["release_id"],next_release["release_id"])
        self.assertEqual(override,mount_override(self.scratch,self.zip,self.sha,self.commit))
        for name in REQUIRED:
            self.assertEqual((old/name).read_bytes(),b"original")
            self.assertEqual((self.scratch/next_release["release_id"]/name).read_bytes(),b"new version")
        self.assertEqual(receipt,stage(self.scratch,self.zip,self.sha,self.commit))

    def test_drift_and_wrong_artifact_fail_closed(self):
        with self.assertRaises(ValueError):
            stage(self.scratch,self.zip,"0"*64,self.commit)
        receipt=stage(self.scratch,self.zip,self.sha,self.commit)
        path=self.scratch/receipt["release_id"]/sorted(REQUIRED)[0]
        path.chmod(0o644)
        path.write_bytes(b"changed!")
        path.chmod(0o444)
        with self.assertRaises(ValueError):
            mount_override(self.scratch,self.zip,self.sha,self.commit)
        with self.assertRaises(ValueError):
            stage(self.scratch,self.zip,self.sha,self.commit)

    def test_extra_file_symlink_and_unsafe_root(self):
        receipt=stage(self.scratch,self.zip,self.sha,self.commit)
        final=self.scratch/receipt["release_id"]
        final.chmod(0o755)
        (final/"extra").symlink_to(self.repo)
        final.chmod(0o555)
        with self.assertRaises(ValueError):
            mount_override(self.scratch,self.zip,self.sha,self.commit)
        with self.assertRaises(ValueError):
            stage(self.repo,self.zip,self.sha,self.commit)


if __name__=="__main__":
    unittest.main()
