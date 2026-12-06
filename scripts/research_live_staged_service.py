"""One-shot synthetic runtime controller; never captures supplier pages.

Fixed root-owned image approval, exclusive durable state, no replay.
The systemd unit owns the controller cgroup and runs cleanup after exit.
"""
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import secrets
import re
import stat
import sys
import time

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_resources import COMPACT_LAB, require_capacity
from intelligence.research_live_recovery import (
    STATE, _directory, _sync_directory, load_binding,
)
from intelligence.research_live_staging import StagedPlan, StageDocker, IMAGE, stage
from intelligence.research_live_staged_boot import boot_and_doctor
from intelligence.research_live_staged_recovery import load_intent, recover_staged
from research_live_pki import packages

APPROVAL = Path("/etc/bakata/research/staged-images.json")
KEYS = {"schema","worker_image","database_image","proxy_image"}


def read_images(path):
    _directory(path.parent,0,0,0o700)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1 or s.st_size>2048):
            raise ValueError("Private image approval required")
        raw=f.read(2049)
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:
                raise ValueError("Duplicate image approval key")
            result[k]=v
        return result
    data=json.loads(raw,object_pairs_hook=unique)
    if (len(raw)>2048 or not isinstance(data,dict) or set(data)!=KEYS
            or data["schema"]!="bakata-synthetic-images-v1"):
        raise ValueError("Exact synthetic image approval required")
    images=tuple(data[k] for k in ("worker_image","database_image","proxy_image"))
    if (not all(isinstance(i,str) and IMAGE.fullmatch(i) for i in images)
            or len(set(images))!=3):
        raise ValueError("Distinct immutable image IDs required")
    return images


@contextmanager
def lifecycle(state):
    _directory(state,0,0,0o700)
    fd=os.open(state/"lifecycle.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        s=os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1):
            raise ValueError("Lifecycle lock metadata mismatch")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def claim(state,run):
    if not isinstance(run,str) or not re.fullmatch(r"pilot-ci-stage-[a-f0-9]{16}",run):
        raise ValueError("Exact synthetic claim required")
    # Claim before issuing any local password or PKI. An incomplete run
    # is blocked for reconciliation, even if no Docker intent exists yet.
    if any((state/name).exists() or (state/name).is_symlink()
           for name in ("current.json","staged-intent.json")):
        raise ValueError("Existing pilot evidence; no replay")
    fd=os.open(state/"staged-claim",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as f:
        f.write(run+"\n")
        f.flush()
        os.fsync(f.fileno())
    _sync_directory(state)


def run_once(state,images):
    if (os.geteuid()!=0 or type(images) is not tuple or len(images)!=3
            or not all(isinstance(i,str) and IMAGE.fullmatch(i) for i in images)
            or len(set(images))!=3):
        raise ValueError("Trusted controller and exact images required")
    with lifecycle(state):
        require_capacity(COMPACT_LAB)
        run="pilot-ci-stage-"+secrets.token_hex(8)
        until=int(time.time())+300
        claim(state,run)
        runs=state/"runs"
        runs.mkdir(mode=0o700,exist_ok=True)
        _directory(runs,0,0,0o700)
        root=runs/run
        root.mkdir(mode=0o700)
        _sync_directory(runs)
        with packages(root,run,until) as pki, closing(PilotLedger.initialize(
                root/"ledger.sqlite",policy(run,"7",1,1,until,"synthetic","a"*64),
                now=int(time.time()))) as ledger:
            os.chown(root/"ledger.sqlite",0,33)
            (root/"ledger.sqlite").chmod(0o640)
            pw=root/"db-password"
            fd=os.open(pw,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o400)
            with os.fdopen(fd,"w") as f:
                f.write(secrets.token_hex(32))
                f.flush()
                os.fchown(f.fileno(),33,33)
                os.fsync(f.fileno())
            plan=StagedPlan(run,until,*images,root,pki/"client")
            docker=StageDocker(plan)
            try:
                binding=stage(state,plan,docker)
                result=boot_and_doctor(state,binding,docker)
                if ledger.status()["state"]!="ready" or result["provider_calls"]!=0:
                    raise ValueError("Unexpected synthetic reservation")
            finally:
                # The outer systemd ExecStopPost retries cleanup only,
                # not the coordinator. Leave all durable evidence intact.
                intent=load_intent(state)
                if intent is None:
                    raise RuntimeError("Missing durable intent; recovery blocked")
                saved,review=intent
                if saved!=plan:
                    raise ValueError("Synthetic intent mismatch")
                recover_staged(saved,review,load_binding(state),StageDocker(saved))
            if (pw.exists() or pki.exists() or ledger.status()["state"]!="ready"):
                raise RuntimeError("Synthetic cleanup incomplete")
            return {"state":"synthetic-cycle-completed","provider_calls":0,
                    "doctor":result["doctor"],"ledger":"preserved"}


def main():
    if len(sys.argv)!=1 or os.geteuid()!=0:
        raise ValueError("Fixed synthetic service invocation required")
    print(json.dumps(run_once(STATE,read_images(APPROVAL)),sort_keys=True))


if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Synthetic service blocked or uncertain; preserve evidence",file=sys.stderr)
        raise SystemExit(1) from None
