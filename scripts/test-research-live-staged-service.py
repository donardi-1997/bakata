"""Offline contract for the fixed one-shot service (no Docker)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from research_live_staged_service import claim, lifecycle, read_images, run_once

ROOT=Path(__file__).resolve().parents[1]
UNIT=ROOT/"infra/research-worker/systemd/bakata-staged-pilot.service"


class ServiceTests(unittest.TestCase):
    def test_unit_is_bounded_manual_cleanup_only(self):
        text=UNIT.read_text()
        for line in (
            "Type=oneshot","Restart=no","KillMode=control-group",
            "TimeoutStartSec=360","TimeoutStopSec=180","SendSIGKILL=yes",
            "ExecStopPost=/usr/bin/python3 -m intelligence.research_live_recovery",
            "RestrictAddressFamilies=AF_UNIX",
            "Requires=docker.service bakata-live-pilot-recovery.service"):
            self.assertIn(line,text.splitlines())
        self.assertNotIn("[Install]",text)
        self.assertNotIn("BAKATA_RESEARCH_LIVE_PROXY",text)
        self.assertNotIn("EnvironmentFile=",text)

    def test_claim_is_immutable(self):
        with TemporaryDirectory() as d:
            state=Path(d)
            claim(state,"pilot-ci-stage-0123456789abcdef")
            with self.assertRaises(FileExistsError):
                claim(state,"pilot-ci-stage-fedcba9876543210")
            self.assertEqual((state/"staged-claim").read_text(),"pilot-ci-stage-0123456789abcdef\n")

    def test_existing_manifest_prevents_claim(self):
        with TemporaryDirectory() as d:
            state=Path(d)
            (state/"current.json").symlink_to(state/"missing")
            with self.assertRaises(ValueError):claim(state,"pilot-ci-stage-0123456789abcdef")
            self.assertFalse((state/"staged-claim").exists())

    @unittest.skipUnless(os.geteuid()==0,"root ownership integration")
    def test_insufficient_capacity_does_not_spend_claim(self):
        with TemporaryDirectory() as d:
            state=Path(d).resolve()
            images=tuple("sha256:"+v*64 for v in "abc")
            with patch("research_live_staged_service.require_capacity",side_effect=ValueError("low memory")) as gate:
                with self.assertRaises(ValueError):run_once(state,images)
            gate.assert_called_once()
            self.assertFalse((state/"staged-claim").exists())
            self.assertFalse((state/"runs").exists())

    @unittest.skipUnless(os.geteuid()==0,"root ownership integration")
    def test_lock_contention(self):
        with TemporaryDirectory() as d:
            state=Path(d).resolve()
            with lifecycle(state):
                with self.assertRaises(BlockingIOError):
                    with lifecycle(state):self.fail("Concurrent creator")
            with lifecycle(state):pass

    @unittest.skipUnless(os.geteuid()==0,"root ownership integration")
    def test_approval_exact_and_private(self):
        with TemporaryDirectory() as d:
            p=Path(d).resolve()/"images.json"
            data={"schema":"bakata-synthetic-images-v1",
                "worker_image":"sha256:"+"a"*64,
                "database_image":"sha256:"+"b"*64,
                "proxy_image":"sha256:"+"c"*64}
            p.write_text(json.dumps(data))
            p.chmod(0o600)
            self.assertEqual(read_images(p),tuple(data[k] for k in (
                "worker_image","database_image","proxy_image")))
            data["proxy_image"]="latest"
            p.write_text(json.dumps(data))
            with self.assertRaises(ValueError):read_images(p)
            p.chmod(0o644)
            with self.assertRaises(ValueError):read_images(p)
            p.unlink()
            p.symlink_to("/etc/passwd")
            with self.assertRaises(OSError):read_images(p)


if __name__=="__main__":unittest.main()
