"""Static local lab contract; the actual Docker rehearsal is a separate CI step."""
import json
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

class LabContract(unittest.TestCase):
    def test_private_compose(self):
        spec=json.loads((ROOT/"infra/research-lab/compose.json").read_text())
        self.assertEqual(set(spec),{"services","networks"})
        self.assertEqual(set(spec["services"]),{"proxy","probe"})
        self.assertEqual(set(spec["networks"]),{"fixture"})
        self.assertIs(spec["networks"]["fixture"]["internal"],True)
        self.assertIs(spec["networks"]["fixture"]["enable_ipv6"],False)
        self.assertEqual(spec["networks"]["fixture"]["ipam"],{"config":[{"subnet":"172.30.253.0/28"}]})
        for name,uid,pkg,ip in (("proxy","61001:61001","PROXY","172.30.253.2"),
                               ("probe","61002:61002","WORKER","172.30.253.3")):
            svc=spec["services"][name]
            self.assertEqual(set(svc),{"image","user","read_only","cap_drop","security_opt","init",
                "pids_limit","mem_limit","restart","entrypoint","environment","volumes","networks",
                "stop_grace_period"} | ({"depends_on"} if name=="probe" else set()))
            self.assertEqual(svc["user"],uid)
            self.assertTrue(svc["read_only"])
            self.assertEqual(svc["cap_drop"],["ALL"])
            self.assertEqual(svc["security_opt"],["no-new-privileges:true"])
            self.assertEqual(svc["restart"],"no")
            self.assertEqual(svc["networks"],{"fixture":{"ipv4_address":ip}})
            self.assertEqual(svc["entrypoint"],["python","-I","/lab/peer.py",name])
            self.assertEqual(svc["volumes"],[
                {"type":"bind","source":"\u0024{BAKATA_LAB_"+pkg+"_PACKAGE:?required}","target":"/pki",
                 "read_only":True,"bind":{"create_host_path":False}},
                {"type":"bind","source":"\u0024{BAKATA_LAB_PEER_SCRIPT:?required}","target":"/lab/peer.py",
                 "read_only":True,"bind":{"create_host_path":False}}])
            self.assertFalse(any("AWS" in key for key in svc["environment"]))

if __name__=="__main__": unittest.main()
