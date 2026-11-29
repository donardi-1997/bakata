"""Hosted disposable Docker failure injection, using only the built fixture image."""
import os
import subprocess
import sys
import time
import uuid
from research_local_watchdog import DockerPair, supervise


def exercise(docker,env,cwd,image):
    for scenario in ("proxy-lost","worker-lost","deadline","coordinator-failed"):
        token=uuid.uuid4().hex
        ids={}
        child=None
        def call(args,timeout=15):
            return subprocess.check_output(docker+args,env=env,cwd=cwd,text=True,timeout=timeout).strip()
        try:
            for role in ("worker","proxy"):
                ids[role]=call(["run","-d","--pull=never","--network","none","--read-only",
                    "--user","61001:61001","--cap-drop","ALL","--security-opt","no-new-privileges",
                    "--pids-limit","16","--memory","64m","--label","bakata.lab.token="+token,
                    "--label","bakata.lab.role="+role,"--entrypoint","python",image,"-c","import time; time.sleep(60)"])
            pair=DockerPair(docker,env,cwd,token=token,worker=ids["worker"],proxy=ids["proxy"])
            if scenario in ("proxy-lost","worker-lost"):
                call(["kill",ids[scenario.split("-")[0]]])
            child=subprocess.Popen([sys.executable,"-I","-c",
                "raise SystemExit(1)" if scenario=="coordinator-failed" else "import time; time.sleep(60)"],
                env=env,cwd=cwd,start_new_session=True)
            try:
                supervise(pair,child,int(time.time())+30,max_seconds=2 if scenario=="deadline" else 15)
            except RuntimeError as exc:
                if str(exc)!="Local capture aborted: "+scenario: raise
            else:
                raise AssertionError("Fault unexpectedly succeeded")
            if child.poll() is None or not all(pair.observe(role).stopped for role in ids):
                raise AssertionError("Fault cleanup unconfirmed")
            print("local watchdog fault verified:",scenario,flush=True)
        finally:
            if child is not None and child.poll() is None:
                from research_local_watchdog import terminate_child
                terminate_child(child)
            if ids:
                call(["rm","-fv",*ids.values()])
