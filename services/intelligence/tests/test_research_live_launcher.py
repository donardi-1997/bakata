from pathlib import Path
import unittest
from intelligence.research_live_launcher import RuntimeBinding,create_arguments,verify_created_worker,WORKER_TMPFS,verify_runtime_limits,DockerPageLauncher
from intelligence.research_live_resources import COMPACT_LAB,COMPACT_CENSUS_2GB,STANDARD,ResourceProfile
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_staging import DB_TMPFS,DB_OPTIONS


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.binding=RuntimeBinding("pilot-ci",1795749000,"sha256:"+"a"*64,"b"*64,
            "sha256:"+"c"*64,"d"*64,"sha256:"+"e"*64,"f"*64,"1"*64,
            Path("/private/pilot"),Path("/private/pilot/pki/client"),"2"*64)
        self.scope={"run":"pilot-ci","store":"7","page":2,"until":1795749000,"attempt":"a"*32}

    def test_fixed_nonsecret_command(self):
        a=create_arguments(self.binding,self.scope,3)
        self.assertEqual(a[-5:],["page","pilot-ci","7","2","a"*32])
        self.assertIn("container:"+"b"*64,a)
        self.assertIn("--read-only",a)
        self.assertIn("--log-driver",a)
        self.assertEqual(a[a.index("--log-driver")+1],"none")
        self.assertEqual(a.count("--mount"),3)
        self.assertTrue(all(a[i+1].endswith(",readonly") for i,x in enumerate(a) if x=="--mount"))
        self.assertNotIn("--privileged",a)
        self.assertNotIn("--tty",a)
        self.assertEqual(a[a.index("--memory-swap")+1],"768m")
        self.assertEqual(a[a.index("--ipc")+1],"private")
        self.assertEqual(a.count("--tmpfs"),2)
        compact=create_arguments(self.binding,self.scope,3,profile=COMPACT_LAB)
        self.assertEqual(compact[compact.index("--memory")+1],"320m")
        self.assertEqual(compact[compact.index("--memory-swap")+1],"320m")
        self.assertEqual(compact,create_arguments(self.binding,self.scope,3,profile=COMPACT_CENSUS_2GB))

    def test_fixed_runtime_caps(self):
        db={"HostConfig":{"Memory":384*1024*1024,"MemorySwap":384*1024*1024,
            "IpcMode":"private","Dns":["127.0.0.1"],"Tmpfs":{"/var/lib/mysql":DB_TMPFS.split(":",1)[1]}},
            "Config":{"Cmd":list(DB_OPTIONS)}}
        proxy={"HostConfig":{"Memory":64*1024*1024,"MemorySwap":64*1024*1024,
            "IpcMode":"private","Dns":["127.0.0.1"]}}
        verify_runtime_limits(db,"database",COMPACT_LAB)
        verify_runtime_limits(proxy,"proxy",COMPACT_LAB)
        verify_runtime_limits(db,"database",COMPACT_CENSUS_2GB)
        verify_runtime_limits(proxy,"proxy",COMPACT_CENSUS_2GB)
        with self.assertRaises(ValueError):
            verify_runtime_limits({**db,"Config":{"Cmd":[]}},"database",COMPACT_CENSUS_2GB)
        with self.assertRaises(ValueError):
            verify_runtime_limits({**db,"HostConfig":{**db["HostConfig"],"Tmpfs":{}}},"database",COMPACT_CENSUS_2GB)
        for key,value in (("Memory",0),("MemorySwap",-1),("IpcMode","host"),("Dns",[]),("Tmpfs",{})):
            with self.subTest(key=key):
                changed={**db,"HostConfig":{**db["HostConfig"],key:value}}
                with self.assertRaises(ValueError):
                    verify_runtime_limits(changed,"database",COMPACT_LAB)
        with self.assertRaises(ValueError):
            verify_runtime_limits(db,"database",STANDARD)
        with self.assertRaises(ValueError):
            verify_runtime_limits({**db,"Config":{"Cmd":[]}},"database",COMPACT_LAB)
        with self.assertRaises(ValueError):
            verify_runtime_limits(proxy,"worker",COMPACT_LAB)

    def test_launcher_profile_explicit_and_standard_default(self):
        ledger=object.__new__(PilotLedger)
        ledger.path=self.binding.root/"ledger.sqlite"
        self.assertEqual(DockerPageLauncher(ledger,self.binding).profile,STANDARD)
        self.assertEqual(DockerPageLauncher(ledger,self.binding,profile=COMPACT_LAB).profile,COMPACT_LAB)
        with self.assertRaises(ValueError):
            DockerPageLauncher(ledger,self.binding,profile=ResourceProfile(1,1,1,1))

    def test_scope_mutations_denied(self):
        for change in ({"run":"pilot-other"},{"page":4},{"page":True},{"store":"0"},{"attempt":"not-a-nonce"},{"until":1}):
            with self.assertRaises(ValueError):
                create_arguments(self.binding,dict(self.scope,**change),3)

    def test_consecutive_ten_page_scope(self):
        for page in (4,13):
            args=create_arguments(self.binding,dict(self.scope,page=page),13,first=4)
            self.assertIn("BAKATA_PILOT_FIRST=4",args)
            self.assertIn("BAKATA_PILOT_LAST=13",args)
        for first,page,last in ((4,3,13),(4,14,13),(4,4,14),(1992,1992,2001)):
            with self.subTest(first=first,page=page,last=last),self.assertRaises(ValueError):
                create_arguments(self.binding,dict(self.scope,page=page),last,first=first)


    def inspected_worker(self):
        b,s=self.binding,self.scope
        return {
            "Image":b.worker_image,"State":{"Status":"created"},
            "Config":{"Labels":{"bakata.pilot.role":"worker","bakata.pilot.run":b.run,
                "bakata.pilot.until":str(b.until),"bakata.pilot.attempt":s["attempt"]},
                "Env":["BAKATA_RESEARCH_LIVE_PILOT=1","BAKATA_PILOT_RUN="+b.run,
                    "BAKATA_PILOT_STORE="+s["store"],"BAKATA_PILOT_LAST=3","BAKATA_PILOT_FIRST=1",
                    "BAKATA_PILOT_UNTIL="+str(b.until)],
                "User":"33:33","Tty":False,"OpenStdin":True,
                "Cmd":["page",s["run"],s["store"],str(s["page"]),s["attempt"]],
                "Entrypoint":["/bin/sh","/opt/bakata/run-live.sh"]},
            "HostConfig":{"NetworkMode":"container:"+b.database,"ReadonlyRootfs":True,
                "Privileged":False,"CapAdd":None,"CapDrop":["ALL"],
                "SecurityOpt":["no-new-privileges"],"PortBindings":{},
                "PublishAllPorts":False,"RestartPolicy":{"Name":"no"},
                "LogConfig":{"Type":"none"},"PidsLimit":64,"Memory":768*1024*1024,
                "MemorySwap":768*1024*1024,"Tmpfs":dict(WORKER_TMPFS),
                "NanoCpus":750000000,"PidMode":"","IpcMode":"private"},
            "Mounts":[{"Type":"bind","RW":False,"Source":str(src),"Destination":dst}
                for src,dst in ((b.root/"ledger.sqlite","/run/bakata-pilot/ledger.sqlite"),
                    (b.root/"db-password","/run/bakata-private/db-password"),
                    (b.client_pki,"/run/bakata-proxy-client"))],
        }

    def test_exact_inspection_contract(self):
        verify_created_worker(self.inspected_worker(),self.binding,self.scope,3)
        obj=self.inspected_worker()
        obj["HostConfig"].update(Memory=320*1024*1024,MemorySwap=320*1024*1024)
        verify_created_worker(obj,self.binding,self.scope,3,profile=COMPACT_LAB)
        with self.assertRaises(ValueError):
            verify_created_worker(obj,self.binding,self.scope,3)

    def test_inspection_drift_denied(self):
        mutations=[
            ("Config","User","0:0"),("Config","Tty",True),
            ("Config","OpenStdin",False),("Config","Cmd",["page","other"]),
            ("Config","Entrypoint",["/bin/sh"]),
            ("Config","Env",["BAKATA_RESEARCH_LIVE_PILOT=1"]),
            ("HostConfig","Privileged",True),("HostConfig","CapAdd",["NET_ADMIN"]),
            ("HostConfig","CapDrop",[]),("HostConfig","SecurityOpt",[]),
            ("HostConfig","NetworkMode","host"),("HostConfig","ReadonlyRootfs",False),
            ("HostConfig","PublishAllPorts",True),("HostConfig","PidsLimit",0),
            ("HostConfig","Memory",0),("HostConfig","MemorySwap",-1),
            ("HostConfig","Tmpfs",{}),("HostConfig","NanoCpus",0),
            ("HostConfig","PidMode","host"),("HostConfig","IpcMode","host"),
            ("HostConfig","IpcMode",""),
            ("HostConfig","Devices",[{"PathOnHost":"/dev/sda"}]),
            ("HostConfig","LogConfig",{"Type":"json-file"}),
            ("HostConfig","RestartPolicy",{"Name":"always"}),
        ]
        for section,key,value in mutations:
            with self.subTest(section=section,key=key):
                obj=self.inspected_worker()
                obj[section][key]=value
                with self.assertRaises(ValueError):
                    verify_created_worker(obj,self.binding,self.scope,3)

    def test_inspection_mount_and_environment_drift_denied(self):
        for mutation in (
            lambda o:o["Mounts"][0].update(RW=True),
            lambda o:o["Mounts"][0].update(Source="/production/ledger.sqlite"),
            lambda o:o["Mounts"].append({"Type":"bind","RW":False,"Source":"/","Destination":"/host"}),
            lambda o:o["Mounts"].append(dict(o["Mounts"][0])),
            lambda o:o["Mounts"].append({"Type":"tmpfs","Destination":"/foreign"}),
            lambda o:o["Config"]["Env"].append("BAKATA_PILOT_STORE=8"),
            lambda o:o["Config"]["Env"].append("BAKATA_RESEARCH_FIXTURE=1"),
            lambda o:o["Config"]["Labels"].update({"bakata.pilot.until":"1"}),
        ):
            obj=self.inspected_worker()
            mutation(obj)
            with self.assertRaises(ValueError):
                verify_created_worker(obj,self.binding,self.scope,3)

if __name__=="__main__":unittest.main()
