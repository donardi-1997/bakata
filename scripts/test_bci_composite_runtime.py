import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from bakata_composite_runtime import CONTRACT, BINDING, load_contract, rehearse, validate_static

POSIX = unittest.skipUnless(os.name == "posix", "release pointer custody requires POSIX")


def build(root, contract):
    releases = root.joinpath("srv/bakata/releases/r1")
    (releases / "wp-content/plugins/bakata-core").mkdir(parents=True)
    payload = releases / "wp-content/plugins/bakata-core/bakata-core.php"
    payload.write_bytes(b"<?php // fixture\n")
    manifest = {"schema": "bakata-release-manifest-v1",
                "files": {"wp-content/plugins/bakata-core/bakata-core.php":
                          hashlib.sha256(payload.read_bytes()).hexdigest()}}
    (releases / "release-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "srv/bakata").mkdir(parents=True, exist_ok=True)
    os.symlink(releases.resolve(), root / "srv/bakata/current")
    lock = root.joinpath("run/lock/bakata-candidate-ops.lock")
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"")
    lock.chmod(0o600)
    root.joinpath("var/lib/bakata/production").mkdir(parents=True)
    root.joinpath("var/backups/bakata-prod-candidate").mkdir(parents=True)
    return releases


class CompositeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_contract(CONTRACT)
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_static_contract_matches_control_binding(self):
        result = validate_static(self.contract, BINDING)
        self.assertEqual(result["binding"], "consistent")
        self.assertEqual(result["containers"], 2)

    @POSIX
    def test_sandbox_layout_rehearses(self):
        build(self.root, self.contract)
        result = rehearse(self.root, self.contract, BINDING)
        self.assertTrue(result["rehearsed"])
        self.assertEqual(result["manifest_files"], 1)
        self.assertEqual(result["installation_marker"], "absent")

    @POSIX
    def test_relative_or_escaping_pointer_rejected(self):
        releases = build(self.root, self.contract)
        current = self.root / "srv/bakata/current"
        current.unlink()
        os.symlink("releases/r1", current)
        with self.assertRaisesRegex(ValueError, "relative release pointer"):
            rehearse(self.root, self.contract)
        current.unlink()
        outside = self.root / "outside"
        outside.mkdir()
        os.symlink(outside.resolve(), current)
        with self.assertRaisesRegex(ValueError, "escapes custody"):
            rehearse(self.root, self.contract)

    @POSIX
    def test_manifest_digest_mismatch_rejected(self):
        releases = build(self.root, self.contract)
        (releases / "wp-content/plugins/bakata-core/bakata-core.php").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            rehearse(self.root, self.contract)

    @POSIX
    def test_install_marker_and_lock_mode_rejected(self):
        build(self.root, self.contract)
        marker = self.root / "var/lib/bakata/production/installation-in-progress"
        marker.write_text("x")
        with self.assertRaisesRegex(ValueError, "installation in progress"):
            rehearse(self.root, self.contract)
        marker.unlink()
        (self.root / "run/lock/bakata-candidate-ops.lock").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unsafe shared lock"):
            rehearse(self.root, self.contract)

    def test_binding_path_mismatch_rejected(self):
        changed = json.loads(json.dumps(self.contract))
        changed["coordination"]["journal"] = "/var/lib/bakata/production/other.json"
        with self.assertRaisesRegex(ValueError, "coordination paths"):
            validate_static(changed, BINDING)


if __name__ == "__main__":
    unittest.main()
