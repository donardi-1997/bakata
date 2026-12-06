from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
import time
import unittest

from intelligence.research_live_launcher import RuntimeBinding, WORKER_TMPFS
from intelligence.research_live_staging import StagedPlan, StageDocker
from intelligence.research_live_staged_boot import worker_args, _check_worker, boot_and_doctor


class BootTests(unittest.TestCase):
    def setUp(self):
        run="pilot-ci-stage-0123456789abcdef"
        root=Path("/private/runs")/run
        self.plan=StagedPlan(run,int(time.time())+120,"sha256:"+"a"*64,
            "sha256:"+"b"*64,"sha256:"+"c"*64,root,root/"pki-test"/"client")
        p=self.plan
        self.binding=RuntimeBinding(run,p.until,p.worker_image,"d"*64,p.database_image,
            "e"*64,p.proxy_image,"f"*64,"1"*64,p.root,p.client_pki,"2"*64)
        self.attempt="3"*32

    def test_boot_modes_only(self):
        for mode in ("bootstrap","doctor"):
            args=worker_args(self.binding,self.plan,mode,self.attempt)
            self.assertEqual(args[-2:],[self.plan.worker_image,mode])
            self.assertIn("container:"+self.binding.database,args)
            self.assertIn("--pull=never",args)
            self.assertNotIn("--publish",args)
            self.assertEqual(args[args.index("--memory")+1],"320m")
            self.assertEqual(args[args.index("--memory-swap")+1],"320m")
            self.assertEqual(args[args.index("--ipc")+1],"private")
            self.assertFalse(any("TOKEN" in v or "BAKATA_PILOT_STORE" in v for v in args))
        for mode in ("page","shell",""):
            with self.assertRaises(ValueError):
                worker_args(self.binding,self.plan,mode,self.attempt)

    def test_reject_binding_drift(self):
        with self.assertRaises(ValueError):
            worker_args(replace(self.binding,worker_image="sha256:"+"9"*64),
                        self.plan,"doctor",self.attempt)

    def worker(self):
        return {"Config":{"Cmd":["doctor"],"Entrypoint":["/bin/sh","/opt/bakata/run-live.sh"],
                "User":"33:33","Tty":False,"OpenStdin":False,
                "Labels":dict(self.plan.labels("worker"),**{"bakata.pilot.attempt":self.attempt}),
                "Env":["BAKATA_RESEARCH_LIVE_PILOT=1"]},
            "State":{"Status":"created","Running":False},
            "HostConfig":{"NetworkMode":"container:"+self.binding.database,
                "ReadonlyRootfs":True,"Privileged":False,"CapAdd":None,"CapDrop":["ALL"],
                "PortBindings":{},"PublishAllPorts":False,"LogConfig":{"Type":"none"},
                "RestartPolicy":{"Name":"no"}, "Memory":320*1024*1024,
                "MemorySwap":320*1024*1024,"NanoCpus":750000000,"PidsLimit":64,
                "IpcMode":"private","Tmpfs":dict(WORKER_TMPFS),"SecurityOpt":["no-new-privileges"]},
            "Mounts":[{"Type":"bind","Source":str(self.binding.root/"db-password"),
                "Destination":"/run/bakata-private/db-password","RW":False}]}

    def test_exact_worker_and_no_live_page(self):
        _check_worker(self.worker(),self.binding,self.plan,"doctor",self.attempt)
        for key,value in (("Cmd",["page"]),("User","0:0"),
                          ("Env",["BAKATA_RESEARCH_LIVE_PILOT=1","BAKATA_PILOT_STORE=7"])):
            obj=self.worker()
            obj["Config"][key]=value
            with self.assertRaises(ValueError):
                _check_worker(obj,self.binding,self.plan,"doctor",self.attempt)

    def test_storage_and_network_drift(self):
        for change in ({"Type":"volume"},{"RW":True},{"Source":"/foreign"}):
            obj=self.worker()
            obj["Mounts"][0].update(change)
            with self.assertRaises(ValueError):
                _check_worker(obj,self.binding,self.plan,"doctor",self.attempt)
        obj=self.worker()
        obj["HostConfig"]["NetworkMode"]="host"
        with self.assertRaises(ValueError):
            _check_worker(obj,self.binding,self.plan,"doctor",self.attempt)

    def test_compact_resource_drift(self):
        for key,value in (("Memory",0),("MemorySwap",-1),("IpcMode","host"),("Tmpfs",{}),("SecurityOpt",[])):
            obj=self.worker();obj["HostConfig"][key]=value
            with self.assertRaises(ValueError):_check_worker(obj,self.binding,self.plan,"doctor",self.attempt)

    def test_missing_manifest_blocks_before_docker(self):
        command=Mock()
        docker=StageDocker(self.plan,command)
        with patch("intelligence.research_live_staged_boot.load_binding",return_value=None):
            with self.assertRaises(ValueError):
                boot_and_doctor(Path("/private"),self.binding,docker)
        command.assert_not_called()

    def test_expired_binding_blocks_before_docker(self):
        command=Mock()
        docker=StageDocker(self.plan,command)
        with patch("intelligence.research_live_staged_boot.load_binding",return_value=self.binding):
            with self.assertRaises(TimeoutError):
                boot_and_doctor(Path("/private"),self.binding,docker,
                    clock=lambda:self.binding.until+1)
        command.assert_not_called()


if __name__=="__main__":unittest.main()
