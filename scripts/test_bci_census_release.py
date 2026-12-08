"""Verify the actual immutable census package; no host writes or credentials."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from research_census_release_package import pack, verify, sha, git, ROOT, SERVICE, TIMER, DROP, CONTROLLER, INITIAL, INFRA, PUBLISHER
from research_census_install_rehearsal import rehearse


class CensusReleaseTests(unittest.TestCase):
    def test_exact_commit_package_and_isolated_import(self):
        commit = git("rev-parse", "HEAD").decode().strip()
        raw = pack(commit)
        self.assertEqual(raw, pack(commit))
        digest = sha(raw)
        manifest = verify(raw, commit, digest)
        with self.assertRaises(ValueError):
            verify(raw+b"x", commit, digest)
        with tempfile.TemporaryDirectory(prefix="bk-census-package-") as temp:
            root = Path(temp)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                # verify() has already compared every member to the reviewed
                # git tree, including path names and file types.
                z.extractall(root)
            release = root/"release"
            deployment = root/"deployment"
            unit = (deployment/SERVICE).read_text()
            self.assertIn("WorkingDirectory="+ROOT+commit, unit)
            self.assertIn("PYTHONPATH="+ROOT+commit+"/services/intelligence:", unit)
            self.assertIn("--publisher "+ROOT+commit+"/"+INFRA+PUBLISHER, unit)
            self.assertIn("--close-active", unit)
            self.assertIn("Persistent=false", (deployment/TIMER).read_text())
            self.assertEqual((root/"boot/research_live_census_boot.py").read_bytes(),
                             (release/"services/intelligence/intelligence/research_live_census_boot.py").read_bytes())
            self.assertFalse(json.loads((deployment/INITIAL).read_text())["approved"])
            template = json.loads((deployment/CONTROLLER).read_text())
            for name in ("ControllerAnchor", "ControllerProfile"):
                self.assertIs(template["Resources"][name]["Properties"]["Enabled"], False)
            env = {"PATH":os.environ.get("PATH","/usr/bin:/bin"),
                   "PYTHONPATH":str(release/"services/intelligence")+os.pathsep+str(release/"scripts"),
                   "PYTHONDONTWRITEBYTECODE":"1", "HOME":str(root),
                   "AWS_EC2_METADATA_DISABLED":"true"}
            subprocess.run([sys.executable,"-c",
                "import intelligence.catalog_census_runtime, intelligence.catalog_census_coordinator, intelligence.research_live_census_boot, research_live_pki, research_live_guarded_service"],
                env=env, cwd=release, check=True, timeout=20)
            # Validate PHP without loading WordPress or executing publication.
            subprocess.run(["php","-l",str(release/INFRA/PUBLISHER)],
                           env=env, cwd=release, check=True, timeout=15)
        recovery = rehearse(raw, commit, digest)
        self.assertEqual(recovery["state"], "CENSUS_INSTALL_RECOVERY_REHEARSAL_PASS")
        self.assertIs(recovery["activation"], False)
        self.assertTrue(recovery["rollback_interrupt_recovered"])
        print(json.dumps(recovery, sort_keys=True), flush=True)
        print(json.dumps({"state":"CENSUS_RELEASE_PACKAGE_VERIFIED",
                          "commit":commit,"sha256":digest,
                          "files":len(manifest["files"]),"bytes":len(raw),
                          "activation":False},sort_keys=True),flush=True)


if __name__ == "__main__":
    unittest.main()
