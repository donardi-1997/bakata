import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_stop import EmergencyStop, persist_intent, load_intent


class StopTests(unittest.TestCase):
    def setUp(self):
        self.binding=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                                   "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
        p=patch("intelligence.research_live_stop.os.geteuid",return_value=0)
        p.start();self.addCleanup(p.stop)
        self.rows=[]
        self.calls=[]
        self.guard=EmergencyStop(self.binding,self.execute)

    def execute(self,args,payload=None):
        self.calls.append((args,payload))
        if args==["-f","-"]:
            self.assertEqual(payload,self.guard.payload())
            self.rows=self.guard.expected()
            return ""
        if args==["-j","list","tables"]:
            rows=[row for row in self.rows if "table" in row]
        else:
            self.assertEqual(args,["-j","list","table","inet",self.guard.table])
            rows=self.rows
        return json.dumps({"nftables":[{"metainfo":{"json_schema_version":1}}]+rows})

    def test_install_and_idempotent_recovery_never_remove(self):
        self.assertEqual(self.guard.close()["state"],"emergency-drop-verified")
        self.assertTrue(self.guard.verify())
        self.guard.close()
        mutations=[c for c in self.calls if c[0]==["-f","-"]]
        self.assertEqual(len(mutations),1)
        self.assertNotIn(b"flush",mutations[0][1])
        self.assertNotIn(b"delete",mutations[0][1])
        self.assertEqual(mutations[0][1].count(b" drop\n"),4)

    def test_drift_blocks_without_replacing_table(self):
        self.rows=copy.deepcopy(self.guard.expected())
        self.rows[-1]["rule"]["expr"][-1]={"accept":None}
        with self.assertRaises(ValueError):self.guard.close()
        self.assertFalse(any(c[0]==["-f","-"] for c in self.calls))

    def test_intent_exclusive_and_partial_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            info=root.lstat()
            meta=SimpleNamespace(st_uid=0,st_gid=0,st_mode=info.st_mode,st_dev=info.st_dev,st_ino=info.st_ino)
            with patch("intelligence.research_live_stop.Path.lstat",return_value=meta):
                persist_intent(root,self.binding)
                with self.assertRaises(FileExistsError):persist_intent(root,self.binding)
                # Emulate root ownership for CI, while still checking file mode and size.
                import os
                real_fstat=os.fstat
                def root_fstat(fd):
                    s=real_fstat(fd)
                    return SimpleNamespace(st_uid=0,st_gid=0,st_mode=s.st_mode,
                                           st_nlink=s.st_nlink,st_size=s.st_size)
                with patch("intelligence.research_live_stop.os.fstat",side_effect=root_fstat):
                    self.assertEqual(load_intent(root),self.binding)
                    (root/"current.json").write_text("{")
                    with self.assertRaises(ValueError):load_intent(root)


if __name__=="__main__":unittest.main()
