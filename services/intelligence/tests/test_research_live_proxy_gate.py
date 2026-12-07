import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from intelligence.research_live_launcher import RuntimeBinding
from intelligence.research_live_proxy_gate import prepare_gate,publish_gate


class GateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.binding=RuntimeBinding("pilot-0123456789abcdef",200,
            "sha256:"+"1"*64,"a"*64,"sha256:"+"2"*64,"b"*64,"sha256:"+"3"*64,
            "c"*64,"d"*64,self.root,self.root/"pki-test"/"client","e"*64)
        for p in (patch("intelligence.research_live_proxy_gate.os.geteuid",return_value=0),
                  patch("intelligence.research_live_proxy_gate._private_path")):
            p.start();self.addCleanup(p.stop)

    def test_publish_once(self):
        path=prepare_gate(self.binding)
        self.assertEqual(list(path.iterdir()),[])
        marker=publish_gate(self.binding,verify_runtime=lambda:True,clock=lambda:100)
        self.assertEqual(marker.read_bytes(),b"pilot-0123456789abcdef 200\n")
        self.assertEqual(marker.stat().st_mode & 0o777,0o444)
        with self.assertRaises(ValueError):
            publish_gate(self.binding,verify_runtime=lambda:True,clock=lambda:100)

    def test_reject_failed_verification(self):
        path=prepare_gate(self.binding)
        with self.assertRaises(ValueError):
            publish_gate(self.binding,verify_runtime=lambda:False,clock=lambda:100)
        self.assertEqual(list(path.iterdir()),[])

    def test_expiry_consumes_partial_claim(self):
        path=prepare_gate(self.binding)
        ticks=iter((100,100,200))
        with self.assertRaises(ValueError):
            publish_gate(self.binding,verify_runtime=lambda:True,clock=lambda:next(ticks))
        self.assertEqual([p.name for p in path.iterdir()],["pending"])
        with self.assertRaises(ValueError):
            publish_gate(self.binding,verify_runtime=lambda:True,clock=lambda:100)

    def test_partial_marker_blocks_replay(self):
        path=prepare_gate(self.binding)
        (path/"pending").write_bytes(b"x")
        with self.assertRaises(ValueError):
            publish_gate(self.binding,verify_runtime=lambda:True,clock=lambda:100)
        self.assertEqual((path/"pending").read_bytes(),b"x")


if __name__=="__main__":unittest.main()
