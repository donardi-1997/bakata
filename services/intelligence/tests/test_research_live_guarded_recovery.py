from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_shape import ShapePlan
from intelligence.research_live_guarded_recovery import load_shape,recover_guarded

MODULE="intelligence.research_live_guarded_recovery"


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state=Path(temp.name).resolve()
        self.boundary=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                                    "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        root=self.state/"runs"/self.boundary.run
        root.mkdir(parents=True,mode=0o700)
        self.plan=ShapePlan(self.boundary,"10.252.218.0/24","10.252.218.3","10.252.218.2",300,
                            "sha256:"+"1"*64,"sha256:"+"2"*64,"sha256:"+"3"*64,
                            root,root/"pki-test"/"client",guarded_proxy=True)

    def test_shape_schema_and_digest(self):
        record=asdict(self.plan)
        for k in ("root","client_pki"):record[k]=str(record[k])
        raw=json.dumps({"schema":"bakata-live-shape-denied-v1","plan":record}).encode()
        path=self.state/"shape-intent.json"
        path.write_bytes(raw);path.chmod(0o600)
        # Portable non-root CI tests exercise schema, actual owner checks
        # are independently tested by the root service rehearsal.
        with patch(MODULE+"._directory"),patch(MODULE+".os.fstat") as fake:
            actual=path.stat()
            fake.return_value=Mock(st_mode=actual.st_mode,st_uid=0,st_gid=0,st_nlink=1,st_size=len(raw))
            self.assertEqual(load_shape(self.state),(self.plan,hashlib.sha256(raw).hexdigest()))
            record["guarded_proxy"]=False
            path.write_text(json.dumps({"schema":"bakata-live-shape-denied-v1","plan":record}))
            with self.assertRaises(ValueError):load_shape(self.state)

    def test_stop_precedes_corrupt_intent(self):
        with patch(MODULE+".load_stop",return_value=self.boundary),patch(MODULE+".EmergencyStop") as stop,patch(MODULE+".load_shape",side_effect=ValueError("corrupt")):
            with self.assertRaises(ValueError):recover_guarded(self.state)
            stop.return_value.close.assert_called_once()

    def test_prebinding_cleanup_retains_guard(self):
        with patch(MODULE+".load_stop",return_value=self.boundary),patch(MODULE+".EmergencyStop") as stop,patch(MODULE+".load_shape",return_value=(self.plan,"a"*64)),patch(MODULE+".load_binding",return_value=None),patch(MODULE+".ShapeDocker") as docker,patch(MODULE+".cleanup_private_files") as cleanup:
            docker.return_value.inventory.return_value=set()
            result=recover_guarded(self.state)
            docker.return_value.cleanup_stopped.assert_called_once()
            cleanup.assert_called_once_with(self.plan)
            stop.return_value.close.assert_called_once()
            stop.return_value.verify.assert_called_once()
            self.assertTrue(result["guard_retained"])
            self.assertFalse(result["late_create_excluded"])


if __name__=="__main__":unittest.main()
