import unittest
from unittest.mock import Mock
from research_local_watchdog import State,supervise,DockerPair

class FakePair:
    def __init__(self,worker=State("running",0),proxy=State("running",0)):
        self.states={"worker":worker,"proxy":proxy}
        self.stops=[]
        self.fail=None
    def observe(self,role):
        if self.fail==("observe",role): raise RuntimeError()
        return self.states[role]
    def stop(self,role):
        self.stops.append(role)
        if self.fail==("stop",role): raise RuntimeError()
        self.states[role]=State("exited",0)

class SupervisorTests(unittest.TestCase):
    def tick(self,pair,code,*,until=110,seconds=10):
        t=[100.]
        child=Mock()
        child.poll.return_value=code
        return supervise(pair,child,until,clock=lambda:t[0],monotonic=lambda:t[0],
            sleep=lambda n:t.__setitem__(0,t[0]+n),terminate=lambda c:None,max_seconds=seconds)

    def test_success_requires_both(self):
        p=FakePair(worker=State("exited",0))
        self.assertEqual(self.tick(p,0)["state"],"completed")
        self.assertEqual(p.stops,["worker","proxy"])
        p=FakePair(worker=State("exited",0))
        with self.assertRaisesRegex(RuntimeError,"deadline"): self.tick(p,None)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_proxy_failure(self):
        p=FakePair(proxy=State("exited",137))
        with self.assertRaisesRegex(RuntimeError,"proxy-lost"): self.tick(p,None)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_worker_failure(self):
        p=FakePair(worker=State("exited",1))
        with self.assertRaisesRegex(RuntimeError,"worker-lost"): self.tick(p,None)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_coordinator_failure(self):
        p=FakePair()
        with self.assertRaisesRegex(RuntimeError,"coordinator-failed"): self.tick(p,1)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_deadline(self):
        p=FakePair()
        with self.assertRaisesRegex(RuntimeError,"deadline"): self.tick(p,None,until=100)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_cleanup_independent(self):
        p=FakePair()
        p.fail=("stop","worker")
        with self.assertRaisesRegex(RuntimeError,"cleanup unconfirmed: worker"): self.tick(p,1)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_inspect_failure(self):
        p=FakePair()
        p.fail=("observe","proxy")
        with self.assertRaisesRegex(RuntimeError,"observation-failed"): self.tick(p,None)
        self.assertEqual(p.stops,["worker","proxy"])

    def test_exact_identity_only(self):
        for worker in ("worker","a"*63,"a"*64):
            with self.assertRaises(ValueError):
                DockerPair([],{},None,token="b"*32,worker=worker,proxy="a"*64)

if __name__=="__main__": unittest.main()
