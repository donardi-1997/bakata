"""Local lab lifecycle supervisor, independent of the capture subprocess.

No AWS clients. Docker operations are scoped to immutable, reviewed container IDs.
"""
from dataclasses import dataclass
import json
import os
import re
import signal
import subprocess
import time


@dataclass(frozen=True)
class State:
    status: str
    exit_code: int

    @property
    def running(self):
        return self.status == "running"

    @property
    def stopped(self):
        return self.status in ("exited", "created", "dead")


class DockerPair:
    def __init__(self, docker, env, cwd, *, token, worker, proxy):
        if (not re.fullmatch(r"[0-9a-f]{32}", token)
                or not all(isinstance(v,str) and re.fullmatch(r"[0-9a-f]{64}",v)
                           for v in (worker,proxy)) or worker==proxy):
            raise ValueError("Exact local container identities required")
        self.docker,self.env,self.cwd=docker,env,cwd
        self.token=token
        self.ids={"worker":worker,"proxy":proxy}

    def _command(self,args):
        return subprocess.check_output(self.docker+args,env=self.env,cwd=self.cwd,
                                       text=True,timeout=8).strip()

    def observe(self,role):
        ident=self.ids[role]
        result=json.loads(self._command(["container","inspect",ident]))
        if not isinstance(result,list) or len(result)!=1:
            raise ValueError("Unverified container")
        obj=result[0]
        labels=obj["Config"]["Labels"] or {}
        if (obj["Id"]!=ident or labels.get("bakata.lab.token")!=self.token
                or labels.get("bakata.lab.role")!=role):
            raise ValueError("Unverified container identity")
        state=obj["State"]
        status=state["Status"]
        code=state["ExitCode"]
        if status not in ("created","running","exited","dead","paused","restarting","removing") or type(code) is not int:
            raise ValueError("Unverified state")
        if state["Running"] is not (status in ("running","paused","restarting")):
            raise ValueError("Inconsistent state")
        return State(status,code)

    def stop(self,role):
        # Identity check immediately before a bounded stop; no lookup by name.
        if not self.observe(role).stopped:
            self._command(["container","stop","--time","2",self.ids[role]])
        if not self.observe(role).stopped:
            raise ValueError("Container stop not confirmed")


def terminate_child(child):
    if child.poll() is not None:
        return
    # Caller must create the child with start_new_session=True.
    try:
        os.killpg(child.pid,signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=3)


def supervise(pair,child,until,*,clock=time.time,monotonic=time.monotonic,
              sleep=time.sleep,terminate=terminate_child,max_seconds=210):
    """Return only after coordinator success, worker exit 0 and both stopped.

    Any unexpected state, timeout or API failure is terminal. One role's
    observation or stop failure cannot prevent attempting cleanup of the other.
    """
    if type(until) is not int or type(max_seconds) is not int or not 1<=max_seconds<=210:
        raise ValueError("Bounded local authorization required")
    limit=monotonic()+min(max_seconds,max(0,until-clock()))
    reason=None
    try:
        while True:
            if clock()>=until or monotonic()>=limit:
                reason="deadline"
                break
            try:
                proxy=pair.observe("proxy")
                worker=pair.observe("worker")
            except Exception:
                reason="observation-failed"
                break
            code=child.poll()
            if not proxy.running:
                reason="proxy-lost"
                break
            if not worker.running and not (worker.status=="exited" and worker.exit_code==0):
                reason="worker-lost"
                break
            if code is not None and code!=0:
                reason="coordinator-failed"
                break
            if code==0 and worker.status=="exited" and worker.exit_code==0:
                reason="completed"
                break
            # A successful worker may exit just before the coordinator validates
            # its final evidence; both must succeed within the same deadline.
            sleep(.25)
    finally:
        failures=[]
        try:
            terminate(child)
        except Exception:
            failures.append("coordinator")
        for role in ("worker","proxy"):
            try:
                pair.stop(role)
            except Exception:
                failures.append(role)
        if failures:
            raise RuntimeError("Local cleanup unconfirmed: "+",".join(failures)) from None
    if reason!="completed":
        raise RuntimeError("Local capture aborted: "+str(reason))
    return {"state":"completed","worker":"stopped","proxy":"stopped"}
