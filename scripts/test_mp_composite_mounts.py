"""Opt-in actual MP artifact staging and readonly mount/rollback proof.

No WP install, DB, provider, activation or production paths. Uses only an
exclusive local sandbox namespace and a pinned local PHP image.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

from bakata_candidate_runtime_layer import stage_mp_layer, verify_runtime_release, MP_PATH
from bakata_prod_release_executor import _point
from bakata_release_mounts import composite_mount_override
from test_bci_runtime_manifest import build_release, unseal

PHP = "sha256:a59cecda6bd7ba9b117d3f1047963fdd6e04f8a87012401831ef3caf44324f9a"


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_MP_COMPOSITE_TEST") == "1",
                     "opt-in local composite MP mounts")
class CompositeMercadoPagoMounts(unittest.TestCase):
    def docker(self, *args):
        process = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
        if process.returncode:
            raise RuntimeError("isolated Docker operation failed: " + args[0])
        return process.stdout.strip()

    def test_official_candidate_and_exact_vendor_rollback(self):
        temporary = tempfile.TemporaryDirectory(prefix="bakata-release-stage-")
        root = Path(temporary.name)
        root.chmod(0o700)
        name = "bakata-sbx-" + uuid.uuid4().hex[:12] + "-prod-proof"
        created = False
        try:
            base = build_release(root, {
                "wp-content/plugins/bakata-core/bakata-core.php": b"<?php // fixture core",
                "wp-content/themes/bakata/style.css": b"/* fixture theme */",
            })
            base_sha = verify_runtime_release(base)["manifest_sha256"]
            original = stage_mp_layer(root, base, base_sha, os.environ["BAKATA_MP_ZIP"], "official-8.11.0")
            candidate = stage_mp_layer(root, base, base_sha, os.environ["BAKATA_MP_CANDIDATE_ZIP"],
                                       "outage-candidate-8.11.0")
            previous, target = Path(original["release_dir"]), Path(candidate["release_dir"])
            current = root / "current"
            ids, observed = [], []
            for release in (previous, target, previous):
                _point(current, release)
                concrete = current.resolve(strict=True)
                override = composite_mount_override(concrete)
                self.assertEqual(override["services"]["wordpress"], override["services"]["cli"])
                if created:
                    self.docker("rm", "-f", name)
                    created = False
                args = ["run", "-d", "--pull=never", "--name", name, "--network", "none",
                        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                        "--pids-limit=32", "--memory=64m"]
                for mount in override["services"]["wordpress"]["volumes"]:
                    args += ["--mount", f"type=bind,source={mount['source']},target={mount['target']},readonly"]
                args += ["--entrypoint", "php", PHP, "-r", "sleep(180);"]
                cid = self.docker(*args)
                created = True
                info = json.loads(self.docker("inspect", name))[0]
                self.assertEqual(info["Id"], cid)
                self.assertEqual(info["Image"], PHP)
                self.assertEqual(info["HostConfig"]["NetworkMode"], "none")
                self.assertEqual(len(info["Mounts"]), 3)
                self.assertTrue(all(not item["RW"] for item in info["Mounts"]))
                # Inspect actual bytes seen by PHP, including the modified method.
                relative = MP_PATH + "src/Configs/Seller.php"
                actual = self.docker("exec", name, "php", "-r",
                                     'echo hash_file("sha256","/var/www/html/' + relative + '");')
                expected = hashlib.sha256((concrete / relative).read_bytes()).hexdigest()
                self.assertEqual(actual, expected)
                # No dormant writable plugin volume or mutable checkout fallback.
                no_write = self.docker("exec", name, "php", "-r",
                    'echo @file_put_contents("/var/www/html/' + MP_PATH +
                    'unexpected.php","fixture") === false ? "readonly" : "UNSAFE";')
                self.assertEqual(no_write, "readonly")
                ids.append(cid)
                observed.append(actual)
            self.assertEqual(observed[0], observed[2])
            self.assertNotEqual(observed[0], observed[1])
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(verify_runtime_release(base)["manifest_sha256"], base_sha)
            print(json.dumps({"proof": "complete-vendor-composite-mount-rollback",
                              "runtime_schema": original["manifest_schema"],
                              "official_runtime_sha256": original["manifest_sha256"],
                              "candidate_runtime_sha256": candidate["manifest_sha256"],
                              "container_ids": ids, "mounted_seller_hashes": observed,
                              "consumers_same_override": ["wordpress", "cli"],
                              "mounts_per_container": 3, "network": "none",
                              "production_ready": False}))
        finally:
            if created:
                self.docker("rm", "-f", name)
            unseal(root)
            temporary.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
