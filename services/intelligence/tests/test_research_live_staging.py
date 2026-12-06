from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import time
import unittest

from intelligence.research_live_staging import (
    StagedPlan, StageDocker, network_args, container_args, stage, teardown,
    verify_compact_network, verify_compact_container, DB_TMPFS, DB_OPTIONS,
)


def plan(state=Path("/private")):
    run="pilot-ci-stage-0123456789abcdef"
    root=state/"runs"/run
    return StagedPlan(run,int(time.time())+120,"sha256:"+"a"*64,
        "sha256:"+"b"*64,"sha256:"+"c"*64,root,root/"pki-test"/"client")


class PlanTests(unittest.TestCase):
    def test_create_only_and_internal(self):
        p=plan()
        for role in ("private","egress"):
            args=network_args(p,role)
            self.assertIn("--internal",args)
            self.assertIn("--ipv6=false",args)
            self.assertIn("com.docker.network.bridge.gateway_mode_ipv4=isolated",args)
            self.assertEqual(args[:2],["network","create"])
        db=container_args(p,"database","d"*64)
        proxy=container_args(p,"proxy","d"*64)
        for args in (db,proxy):
            self.assertEqual(args[0],"create")
            self.assertNotIn("--publish",args)
            self.assertNotIn("--privileged",args)
            self.assertIn("--pull=never",args)
        self.assertEqual(db[db.index("--memory")+1],"384m")
        self.assertEqual(db[db.index("--memory-swap")+1],"384m")
        self.assertEqual(proxy[proxy.index("--memory")+1],"64m")
        self.assertEqual(proxy[proxy.index("--memory-swap")+1],"64m")
        self.assertEqual(db[db.index("--tmpfs")+1],DB_TMPFS)
        self.assertEqual(tuple(db[-len(DB_OPTIONS):]),DB_OPTIONS)
        self.assertIn("--tmpfs",db)
        self.assertIn("MARIADB_PASSWORD_FILE=/run/bakata-private/db-password",db)
        self.assertFalse(any(v.startswith("MARIADB_PASSWORD=") for v in db))
        self.assertIn("--read-only",proxy)
        self.assertFalse(any(v.startswith("BAKATA_RESEARCH_LIVE_PROXY=") for v in proxy))

    def test_compact_inspection_contract(self):
        net={"Internal":True,"Driver":"bridge","EnableIPv6":False,
             "Options":{"com.docker.network.bridge.gateway_mode_ipv4":"isolated"}}
        verify_compact_network(net)
        for change in ({"EnableIPv6":True},{"Options":{}},{"Internal":False}):
            with self.assertRaises(ValueError):verify_compact_network(dict(net,**change))
        for role,limit in (("database",384),("proxy",64)):
            obj={"HostConfig":{"Memory":limit*1024*1024,"MemorySwap":limit*1024*1024,
                    "Privileged":False,"IpcMode":"private","Dns":["127.0.0.1"],
                    "Tmpfs":{"/var/lib/mysql":DB_TMPFS.split(":",1)[1]}},
                 "Config":{"Cmd":list(DB_OPTIONS)}}
            verify_compact_container(obj,role)
            for key,value in (("Memory",0),("MemorySwap",-1),("Dns",[]),("Privileged",True)):
                bad=dict(obj,HostConfig=dict(obj["HostConfig"],**{key:value}))
                with self.assertRaises(ValueError):verify_compact_container(bad,role)

    def test_reject_live_scope_and_unpinned_image(self):
        p=plan()
        for change in ({"run":"pilot-live"},{"worker_image":"latest"},
                       {"client_pki":Path("/etc/client")},{"until":True}):
            with self.assertRaises(ValueError):replace(p,**change)
        with self.assertRaises(ValueError):container_args(p,"database","bridge")

    def test_verification_rejects_external_network(self):
        p=plan()
        d=StageDocker(p,Mock())
        d.inspect=Mock(return_value={"Labels":p.labels("private"),"Internal":False,
            "Driver":"bridge","Name":p.run+"-private"})
        with self.assertRaises(ValueError):d.verify("network","d"*64,"private")

    def test_proxy_live_flag_and_db_volume_denied(self):
        p=plan()
        d=StageDocker(p,Mock())
        for role in ("proxy","database"):
            obj={"Config":{"Labels":p.labels(role),"Env":["BAKATA_RESEARCH_LIVE_PROXY=1"]},
                "Image":getattr(p,role+"_image"),"State":{"Status":"created","Running":False},
                "HostConfig":{"PortBindings":{},"PublishAllPorts":False,"RestartPolicy":{"Name":"no"},
                    "LogConfig":{"Type":"none"},"ReadonlyRootfs":True,"CapDrop":["ALL"],
                    "Tmpfs":{"/var/lib/mysql":"rw"}},
                "Mounts":[{"Type":"volume"}] if role=="database" else []}
            d.inspect=Mock(return_value=obj)
            with self.assertRaises(ValueError):d.verify("container","d"*64,role)

    def test_uncertain_create_rolls_back_known_ids_only(self):
        p=plan()
        d=Mock()
        d.plan=p
        d.create.side_effect=["d"*64,RuntimeError("uncertain")]
        with patch("intelligence.research_live_staging.os.geteuid",return_value=0), patch(
            "intelligence.research_live_staging._directory"), patch("intelligence.research_live_staging._private_path"), patch(
            "intelligence.research_live_staging._intent",return_value="f"*64), patch(
            "intelligence.research_live_staging.persist_binding") as publish:
            with self.assertRaises(RuntimeError):stage(Path("/private"),p,d)
            publish.assert_not_called()
        d.rollback_created.assert_called_once_with()

    def test_binding_published_after_creation_and_topology(self):
        p=plan()
        d=Mock()
        d.plan=p
        private,egress,db,proxy=("d"*64,"e"*64,"f"*64,"1"*64)
        d.create.side_effect=[private,egress,db,proxy]
        def verify(kind,ident,role):
            if kind=="network":return {"Name":p.run+"-"+role}
            keys=[private] if role=="database" else [private,egress]
            return {"NetworkSettings":{"Networks":{k:{"NetworkID":""} for k in keys}}}
        d.verify.side_effect=verify
        with patch("intelligence.research_live_staging.os.geteuid",return_value=0), patch(
            "intelligence.research_live_staging._directory"), patch("intelligence.research_live_staging._private_path"), patch(
            "intelligence.research_live_staging._intent",return_value="2"*64), patch(
            "intelligence.research_live_staging.persist_binding") as publish:
            result=stage(Path("/private"),p,d)
        publish.assert_called_once_with(Path("/private"),result)
        self.assertEqual((result.database,result.proxy),(db,proxy))
        d.call.assert_called_once_with(["network","connect",egress,proxy])
        d.rollback_created.assert_not_called()


if __name__=="__main__":unittest.main()
