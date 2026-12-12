"""Synthetic PHP bridge contract. No production installation or bootstrap."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php"
BRIDGE = ROOT / "infra/ops-control/c1-first-release-bridge.php"


class FirstReleaseBridgeTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Native bridge requires exact POSIX PHP reflection paths")
    def test_bridge_modes(self):
        php = shutil.which("php")
        if not php and os.environ.get("GITHUB_ACTIONS") == "true":
            self.fail("PHP required on hosted validation runner")
        if not php:
            self.skipTest("PHP not installed")
        for mode in ("legacy","native","companion-missing","companion-drift","native-drift",
                     "flag-false","cron-disabled-missing","http-unblocked","direct-cron","preloaded"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root=Path(folder)
                companion=root/"mu-plugins/bakata-c1-bridge/guard.php"
                companion.parent.mkdir(parents=True)
                shutil.copyfile(BRIDGE,root/"mu-plugins/000-bakata-c1-first-release.php")
                if mode!="companion-missing":
                    shutil.copyfile(GUARD,companion)
                if mode=="companion-drift":
                    companion.write_bytes(companion.read_bytes()+b"\n")
                if mode in ("native","native-drift"):
                    native=root/"plugins/bakata-core/src/Observability/C1SchedulerContainment.php"
                    native.parent.mkdir(parents=True)
                    shutil.copyfile(GUARD,native)
                    if mode=="native-drift":
                        native.write_bytes(native.read_bytes()+b"\n")
                result=subprocess.run([php,str(ROOT/"scripts/test-bci-c1-first-release-bridge.php"),
                                       str(root),mode],capture_output=True,text=True,timeout=15)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                self.assertIn("C1_FIRST_RELEASE_BRIDGE "+mode+" PASS",result.stdout)


if __name__=="__main__":
    unittest.main()
