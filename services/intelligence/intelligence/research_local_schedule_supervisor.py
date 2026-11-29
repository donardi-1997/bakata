"""Bounded one-shot supervisor for the offline local import scheduler.

Cooperative callers use this wrapper, not the unsupervised tick CLI.
No timer, connector, provider or network operations.
"""
import argparse
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

from .research_local_receipts import LocalReceipts
from .research_local_schedule import LocalSchedule, MAX_RUNTIME
from .research_receipts import timestamp


@contextmanager
def exclusive(root):
    path=LocalReceipts._path(Path(root)/".scheduler-supervisor.lock")
    fd=os.open(path,os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
            raise ValueError("Private supervisor lock required")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _run(command,*,seconds,fd=None,until=None):
    """Private process harness. The public wrapper supplies a fixed command."""
    if type(seconds) is not int or not 1<=seconds<=MAX_RUNTIME:
        raise ValueError("Invalid supervisor timeout")
    started=time.monotonic()
    child=subprocess.Popen(command,stdin=subprocess.DEVNULL,
        env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","PYTHONDONTWRITEBYTECODE":"1"},
        start_new_session=True,pass_fds=() if fd is None else (fd,))
    try:
        while True:
            remaining=seconds-(time.monotonic()-started)
            if until is not None:
                remaining=min(remaining,until-time.time())
            if remaining<=0:
                raise TimeoutError("Scheduler deadline reached; inspect durable state")
            try:
                code=child.wait(timeout=min(.25,remaining))
            except subprocess.TimeoutExpired:
                continue
            if code!=0:
                raise RuntimeError("Scheduler failed; inspect durable state")
            return code
    finally:
        if child.poll() is None:
            # No grace interval during which an expired process could commit.
            # Fixed reviewed worker does not create subprocesses.
            try: os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            try: child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise RuntimeError("Scheduler termination unconfirmed") from None


def supervised_tick(root,*,seconds=MAX_RUNTIME):
    root=Path(root)
    with exclusive(root) as fd:
        with closing(LocalSchedule(root)) as s:
            before=s.status()
            now=timestamp(int(time.time()))
            if before["state"]!="ready" or now<before["due"]:
                return {"supervisor":"no-launch","schedule":before}
            # An expired authorization may only be marked expired, not imported.
            if now>=before["until"] or now>=before["due"]+300 or now+MAX_RUNTIME>before["until"]:
                return {"supervisor":"no-launch","schedule":s.tick(clock=lambda:now)}
        package_root=Path(__file__).resolve().parents[1]
        # -I ignores inherited Python environment; explicit trusted module root.
        command=[sys.executable,"-I","-c",
            "import sys; sys.path.insert(0,sys.argv.pop(1)); from intelligence.research_local_schedule import main; main()",
            str(package_root),"--root",str(root),"tick"]
        _run(command,seconds=seconds,fd=fd,until=before["until"])
        with closing(LocalSchedule(root)) as s:
            after=s.status()
            if after["state"]=="claimed":
                raise RuntimeError("Scheduler returned with unresolved claim")
            return {"supervisor":"child-exited","schedule":after}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--seconds",type=int,default=MAX_RUNTIME)
    a=p.parse_args()
    def interrupted(signum,frame):
        raise InterruptedError("Supervisor interrupted")
    signal.signal(signal.SIGTERM,interrupted)
    print(json.dumps(supervised_tick(a.root,seconds=a.seconds),sort_keys=True))


if __name__=="__main__": main()
