"""Offline tests of Windows ACL preflight integration."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bbr_identity


class AclTests(unittest.TestCase):
    def test_valid_report(self):
        report = {"status": "acl-preflight-pass", "checked": 3, "findings": []}
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(report).encode(), b"")) as run:
            bbr_identity.verify_windows_acl(Path("synthetic"))
            self.assertIn("-NonInteractive", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_invalid_reports(self):
        for code, body in (
            (2, b"{}"), (0, b"not json"), (0, b"null"),
            (0, b'{"status":"acl-preflight-pass","checked":3,"findings":["unsafe"]}'),
            (0, b'{"status":"acl-preflight-pass","checked":true,"findings":[]}'),
            (0, b'{"status":"acl-preflight-pass","checked":1,"findings":[]}'),
        ):
            with self.subTest(code=code, body=body):
                with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                        [], code, body, b"")):
                    with self.assertRaises(ValueError):
                        bbr_identity.verify_windows_acl(Path("synthetic"))

    def test_execution_failure(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("powershell", 30)):
            with patch.object(subprocess, "run", side_effect=error):
                with self.assertRaises(type(error)):
                    bbr_identity.verify_windows_acl(Path("synthetic"))


if __name__ == "__main__":
    unittest.main()
