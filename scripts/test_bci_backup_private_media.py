"""Both backup producers must leave the private WhatsApp media out (S2).

Runs the real archive commands on POSIX with GNU tar and bsdtar when installed.
"""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "wp-content/bakata-private-media"
KEPT = (
    "wp-config.php",
    ".htaccess",
    "wp-content/uploads/2026/photo.jpg",
    "wp-content/uploads/bakata-private-media/public-namesake",
    "wp-content/bakata-private-media-notes/readme.txt",
    "wp-content/plugins/bakata-core/bakata-private-media",
    "extra/wp-content/bakata-private-media/nested",
)
OMITTED = (PRIVATE + "/.htaccess", PRIVATE + "/0123abcd", PRIVATE + "/sub/deeper")


def gnu_tar():
    if sys.platform == "win32" or not shutil.which("tar"):
        return False
    return "GNU tar" in subprocess.run(["tar", "--version"], capture_output=True,
                                       text=True).stdout


@unittest.skipUnless(sys.platform != "win32", "needs POSIX")
class PrivateMediaStaysOutOfBackups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.volume = self.base / "volume"
        for name in KEPT + OMITTED:
            path = self.volume / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        self.target = self.base / "wordpress.tar.gz"

    def assert_archive(self):
        with tarfile.open(self.target) as archive:
            members = {m.name: m for m in archive.getmembers()}
            files = {name for name, m in members.items() if m.isfile()}
            self.assertEqual(files, {"./" + name for name in KEPT})
            for name in members:
                self.assertFalse(name == "./" + PRIVATE or name.startswith("./" + PRIVATE + "/"),
                                 name)
            for name in KEPT:
                self.assertEqual(archive.extractfile("./" + name).read().decode(), name)

    def release_recovery_point(self, tar):
        tools = self.base / "bin"
        tools.mkdir()
        (tools / "tar").symlink_to(Path(tar).resolve())
        spec = importlib.util.spec_from_file_location(
            "backup_private_media", ROOT / "scripts/bakata_prod_backup.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules):
            spec.loader.exec_module(module)
        with mock.patch.dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"]):
            module.archive_wordpress(self.target, self.volume)
        self.assert_archive()

    @unittest.skipUnless(gnu_tar(), "needs GNU tar")
    def test_release_gnu_tar(self):
        self.release_recovery_point(shutil.which("tar"))

    @unittest.skipUnless(shutil.which("bsdtar"), "needs bsdtar")
    def test_release_bsdtar(self):
        self.release_recovery_point(shutil.which("bsdtar"))

    @unittest.skipUnless(gnu_tar(), "needs GNU tar as used in the WordPress image")
    def test_daily_host_backup(self):
        text = (ROOT / "infra/prod4gb/bakata-prod-backup").read_text(encoding="utf-8")
        lines = [line for line in text.splitlines()
                 if line.startswith("docker exec bakata-cutover-wp tar ")]
        self.assertEqual(len(lines), 1)
        command = (lines[0].replace("docker exec bakata-cutover-wp ", "")
                   .replace("/var/www/html", '"$VOLUME"'))
        subprocess.run(["bash", "-euc", command], check=True,
                       env={"PATH": "/usr/bin:/bin", "VOLUME": str(self.volume),
                            "ST": str(self.base)})
        self.assert_archive()


if __name__ == "__main__":
    unittest.main()
