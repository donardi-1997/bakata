from pathlib import Path
from types import SimpleNamespace
import json
import unittest

from intelligence.research_live_launcher import RuntimeBinding
from intelligence.research_live_supervisor import DockerRuntime, supervise


def binding():
    return RuntimeBinding("pilot-ci",110,"sha256:"+"a"*64,"b"*64,
        "sha256:"+"c"*64,"d"*64,"sha256:"+"e"*64,"f"*64,"1"*64,
        Path("/private/pilot"),Path("/private/pilot/pki/client"),"2"*64)


class FakeRuntime:
    def __init__(self):
        self.binding=binding()
        self.events=[]
        self.fail=set()

    def action(self,name):
        self.events.append(name)
        if name in self.fail:
            raise RuntimeError("synthetic failure")

    def observe(self): self.action("observe")
    def remove_fixed(self,role): self.action(role)
    def remove_workers(self): self.action("workers")
    def confirm_absent(self): self.action("inventory")


class SupervisorTests(unittest.TestCase):
    def run_guard(self,r,code,now=100):
        t=[float(now)]
        child=SimpleNamespace(poll=lambda:code)
        return supervise(r,child,110,clock=lambda:t[0],monotonic=lambda:t[0],
            sleep=lambda n:t.__setitem__(0,t[0]+n),
            terminate=lambda c:r.action("coordinator"))

    def test_exit_zero_only_after_cleanup(self):
        r=FakeRuntime()
        result=self.run_guard(r,0)
        self.assertEqual(result["containers"],"absent")
        self.assertEqual(result["volumes"],"not-verified")
        self.assertEqual(r.events,["observe","proxy","coordinator","workers","database","inventory"])

    def test_failure_and_deadline(self):
        for code,now,reason in ((1,100,"coordinator-failed"),(None,110,"deadline"),(None,100,"deadline")):
            with self.subTest(reason=reason,now=now):
                r=FakeRuntime()
                with self.assertRaisesRegex(RuntimeError,reason):
                    self.run_guard(r,code,now)
                self.assertEqual(r.events[-5:],["proxy","coordinator","workers","database","inventory"])

    def test_observation_failure(self):
        r=FakeRuntime()
        r.fail={"observe"}
        with self.assertRaisesRegex(RuntimeError,"observation-failed"):
            self.run_guard(r,None)
        self.assertEqual(r.events[-5:],["proxy","coordinator","workers","database","inventory"])

    def test_cleanup_failure_does_not_skip_other_roles(self):
        r=FakeRuntime()
        r.fail={"proxy","workers"}
        with self.assertRaisesRegex(RuntimeError,"cleanup unconfirmed: proxy,workers"):
            self.run_guard(r,0)
        self.assertEqual(r.events[-5:],["proxy","coordinator","workers","database","inventory"])

    def test_egress_closed_before_any_docker_cleanup(self):
        r=FakeRuntime()
        guard=SimpleNamespace(binding=SimpleNamespace(run=r.binding.run),until=110,
                              observe=lambda:r.action("egress-observe"),
                              close=lambda:r.action("egress-close"))
        result=supervise(r,SimpleNamespace(poll=lambda:0),110,
            clock=lambda:100,monotonic=lambda:100,sleep=lambda n:None,
            terminate=lambda c:r.action("coordinator"),egress=guard)
        self.assertEqual(result["egress"],"closed")
        self.assertEqual(r.events,["egress-observe","observe","egress-close","proxy",
                                   "coordinator","workers","database","inventory"])

    def test_egress_failure_still_attempts_all_cleanup(self):
        r=FakeRuntime()
        r.fail={"egress-observe","egress-close"}
        guard=SimpleNamespace(binding=SimpleNamespace(run=r.binding.run),until=110,
                              observe=lambda:r.action("egress-observe"),
                              close=lambda:r.action("egress-close"))
        with self.assertRaisesRegex(RuntimeError,"cleanup unconfirmed: egress"):
            supervise(r,SimpleNamespace(poll=lambda:None),110,
                clock=lambda:100,monotonic=lambda:100,sleep=lambda n:None,
                terminate=lambda c:r.action("coordinator"),egress=guard)
        self.assertEqual(r.events,["egress-observe","egress-close","proxy",
                                   "coordinator","workers","database","inventory"])

    def test_egress_scope_mismatch_rejected(self):
        r=FakeRuntime()
        guard=SimpleNamespace(binding=SimpleNamespace(run="other-run"),until=110)
        with self.assertRaisesRegex(ValueError,"scope mismatch"):
            supervise(r,SimpleNamespace(poll=lambda:None),110,egress=guard)
        self.assertEqual(r.events,[])

    def test_expiry_during_observation_is_not_success(self):
        r=FakeRuntime()
        t=[109.]
        def observe(): t[0]=111.
        r.observe=observe
        with self.assertRaisesRegex(RuntimeError,"deadline"):
            supervise(r,SimpleNamespace(poll=lambda:0),110,clock=lambda:t[0],
                monotonic=lambda:t[0],sleep=lambda n:None,terminate=lambda c:None)


class FakeDocker:
    def __init__(self):
        self.binding=binding()
        self.objects={}
        self.removed=[]
        self.add(self.binding.proxy,"proxy",self.binding.proxy_image)
        self.add(self.binding.database,"database",self.binding.database_image)
        self.add("3"*64,"worker",self.binding.worker_image)

    def add(self,ident,role,image):
        attempt="4"*32
        self.objects[ident]={"Id":ident,"Image":image,"Name":"/bk-pilot-page-"+attempt,
            "Config":{"Labels":{"bakata.pilot.run":self.binding.run,"bakata.pilot.role":role,
                "bakata.pilot.until":str(self.binding.until),"bakata.pilot.attempt":attempt}},
            "State":{"Status":"running","Running":True},
            "HostConfig":{"NetworkMode":"container:"+self.binding.database,
                "RestartPolicy":{"Name":"no"}}}

    def __call__(self,args,timeout=5):
        if args[:2]==["container","ls"]:
            items=list(self.objects.values())
            for i,arg in enumerate(args):
                if arg!="--filter":continue
                key,value=args[i+1].split("=",1)
                if key=="id":items=[o for o in items if o["Id"]==value]
                elif key=="label":
                    k,v=value.split("=",1)
                    items=[o for o in items if o["Config"]["Labels"].get(k)==v]
                else:raise AssertionError("unexpected filter")
            output="".join(o["Id"]+"\n" for o in items)
        elif args[:2]==["container","inspect"]:
            output=json.dumps([self.objects[args[-1]]])
        elif args[:3]==["container","rm","--force"]:
            ident=args[-1]
            self.removed.append(ident)
            del self.objects[ident]
            output=ident+"\n"
        else:raise AssertionError("unexpected command")
        return SimpleNamespace(returncode=0,stdout=output.encode())


class RuntimeTests(unittest.TestCase):
    def test_exact_scope_leaves_other_runs_untouched(self):
        docker=FakeDocker()
        other="5"*64
        docker.add(other,"worker",docker.binding.worker_image)
        docker.objects[other]["Config"]["Labels"]["bakata.pilot.run"]="pilot-other"
        r=DockerRuntime(docker.binding,docker)
        r.observe()
        r.remove_fixed("proxy")
        r.remove_workers()
        r.remove_fixed("database")
        r.confirm_absent()
        self.assertEqual(docker.removed,[docker.binding.proxy,"3"*64,docker.binding.database])
        self.assertEqual(set(docker.objects),{other})
        r.remove_fixed("proxy")

    def test_drift_is_not_deleted(self):
        for key,value in (("Image","sha256:"+"9"*64),("Name","/unrelated")):
            docker=FakeDocker()
            ident="3"*64
            docker.objects[ident][key]=value
            r=DockerRuntime(docker.binding,docker)
            with self.assertRaisesRegex(RuntimeError,"Worker cleanup unconfirmed"):
                r.remove_workers()
            self.assertEqual(docker.removed,[])
            with self.assertRaises(RuntimeError):r.confirm_absent()

    def test_fixed_identity_drift_is_not_deleted(self):
        docker=FakeDocker()
        docker.objects[docker.binding.proxy]["Config"]["Labels"]["bakata.pilot.run"]="pilot-other"
        r=DockerRuntime(docker.binding,docker)
        with self.assertRaises(ValueError):r.remove_fixed("proxy")
        self.assertEqual(docker.removed,[])

    def test_fixed_runtime_failure(self):
        docker=FakeDocker()
        docker.objects[docker.binding.proxy]["State"]["Status"]="exited"
        with self.assertRaises(RuntimeError):DockerRuntime(docker.binding,docker).observe()


if __name__=="__main__":unittest.main()
