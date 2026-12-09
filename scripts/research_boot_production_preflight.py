#!/usr/bin/env python3
"""Read-only production migration preflight for already-reconciled runs.

Run as root with the exact reviewed release on PYTHONPATH. No start, stop,
cleanup, firewall mutation, credential retrieval or new state creation.
A successful observation is not an installation authorization or a fence
against a concurrent creator after the locks are released.
"""
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time

from intelligence.research_live_guarded_recovery import load_shape
from intelligence.research_live_recovery import _directory, load_binding
from intelligence.research_live_staged_recovery import load_intent
from intelligence.research_live_stop import EmergencyStop, load_intent as load_stop
from intelligence.research_live_historical_stop import production as historical_stop

from intelligence.production_host import verify as verify_production_host

BASE=Path("/var/lib/bakata-research")
UNITS=("bakata-guarded-boot-stop.service","bakata-live-egress-stop.service",
       "bakata-guarded-boot-recovery.service")
OLD="bakata-live-pilot-recovery.service"
DOCKER=("/usr/bin/docker","--host","unix:///var/run/docker.sock")
COMMERCIAL=("bakata-wordpress-1","bakata-db-1")


def require(condition,reason):
    if not condition:raise ValueError(reason)


def command(*args):
    return subprocess.check_output(args,stderr=subprocess.DEVNULL,timeout=15).decode().strip()


def absent(p):return not os.path.lexists(p)


def secure_file(p,uid=0,gid=0,mode=0o600):
    s=p.lstat()
    require(p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and
            (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))==(uid,gid,mode),
            "Private file metadata mismatch")


def digest(p):
    secure_file(p)
    require(0<p.stat().st_size<=8192,"Metadata size invalid")
    return hashlib.sha256(p.read_bytes()).hexdigest()


@contextmanager
def existing_lock(state):
    _directory(state,0,0,0o700)
    path=state/"lifecycle.lock"
    secure_file(path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(fd)
        require((s.st_dev,s.st_ino)==(path.stat().st_dev,path.stat().st_ino) and
                stat.S_ISREG(s.st_mode) and s.st_uid==s.st_gid==0 and
                s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o600,"Lock drift")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:os.close(fd)


def check_pair(plan,review,binding,now):
    require(binding is not None,"Missing published binding")
    fields=("run","until","worker_image","database_image","proxy_image","root","client_pki")
    require(all(getattr(plan,k)==getattr(binding,k) for k in fields) and
            review==binding.network_review_sha256,"Durable binding mismatch")
    require(binding.until<now,"Run not expired")
    _directory(binding.root.parent,0,0,0o700)
    _directory(binding.root,0,0,0o700)
    require(absent(binding.root/"db-password") and absent(binding.client_pki.parent),
            "Private runtime material remains")
    secure_file(binding.root/"ledger.sqlite",0,33,0o640)
    # Exact IDs and run labels are checked independently, without removing anything.
    for ident in (binding.database,binding.proxy):
        require(not command(*DOCKER,"container","ls","-aq","--no-trunc","--filter","id="+ident),
                "Published container still present")
    for ident in (binding.private_network,binding.egress_network):
        require(not command(*DOCKER,"network","ls","-q","--no-trunc","--filter","id="+ident),
                "Published network still present")


def guarded(state,now):
    plan,review=load_shape(state)
    binding=load_binding(state)
    stop=load_stop(state/"stop")
    require(plan.boundary==stop,"Independent guard intent mismatch")
    check_pair(plan,review,binding,now)
    require(EmergencyStop(stop).verify() is True,"Kernel guard missing or drifted")
    return {"run":plan.run,"intent_sha256":review,"binding_sha256":digest(state/"current.json"),
            "stop_sha256":digest(state/"stop/current.json"),"guard_verified":True}


def staged(state,now):
    plan,review=load_intent(state)
    binding=load_binding(state)
    claim=state/"staged-claim"
    secure_file(claim)
    require(claim.stat().st_size<=128 and claim.read_text()==plan.run+"\n","Staged claim mismatch")
    check_pair(plan,review,binding,now)
    return {"run":plan.run,"intent_sha256":review,"binding_sha256":digest(state/"current.json"),
            "claim_sha256":digest(claim)}


def daemon():
    fields=command("/usr/bin/systemctl","show","docker.service","-p","MainPID","-p","InvocationID","-p","ActiveState")
    data=dict(line.split("=",1) for line in fields.splitlines())
    require(data.get("ActiveState")=="active" and int(data["MainPID"])>0 and len(data["InvocationID"])==32,
            "Docker unavailable")
    return data


def commerce():
    result={}
    for name in COMMERCIAL:
        obj=json.loads(command(*DOCKER,"container","inspect",name))
        require(len(obj)==1 and obj[0]["Name"]=="/"+name,"Commercial identity mismatch")
        state=obj[0]["State"]
        require(state["Running"] is True and state["Health"]["Status"]=="healthy","Commercial health not confirmed")
        result[name]={"id":obj[0]["Id"],"started_at":state["StartedAt"],"health":"healthy"}
    return result


def no_pilot():
    for args in (("container","ls","-aq"),("network","ls","-q")):
        require(not command(*DOCKER,*args,"--filter","label=bakata.pilot.run"),"Pilot resources remain")


def inspect_production():
    require(os.geteuid()==0,"Exact production host required")
    verify_production_host()
    from intelligence.reader_admission import verify as verify_reader_admission
    verify_reader_admission()
    _directory(BASE,0,0,0o700)
    require(absent(BASE/"live-egress"),"Unexpected live egress state")
    require(absent(Path("/opt/bakata/research-boot")),"Release root already exists; review separately")
    for name in UNITS:
        require(command("/usr/bin/systemctl","show",name,"-p","LoadState","--value")=="not-found",
                "Unexpected existing boot unit")
    for name in ("bakata-guarded-rehearsal.service","bakata-staged-pilot.service"):
        require(command("/usr/bin/systemctl","show",name,"-p","ActiveState","--value")=="inactive",
                "Research creator not inactive")
    old=Path("/etc/systemd/system")/OLD
    s=old.lstat()
    require(old.resolve()==old and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and
            s.st_uid==s.st_gid==0 and stat.S_IMODE(s.st_mode) in (0o600,0o644) and 0<s.st_size<=8192,
            "Prior unit metadata mismatch")
    require(command("/usr/bin/systemctl","is-enabled",OLD)=="enabled","Prior recovery not enabled")
    require(command("/usr/bin/systemctl","is-active",OLD)=="active","Prior recovery not active")
    link=Path("/etc/systemd/system/multi-user.target.wants")/OLD
    require(link.is_symlink() and link.resolve()==old and link.lstat().st_uid==0,"Prior enablement link mismatch")
    initial_daemon=daemon()
    initial_commerce=commerce()
    with ExitStack() as locks:
        for scope in ("guarded-rehearsal","live-pilot"):locks.enter_context(existing_lock(BASE/scope))
        no_pilot()
        now=int(time.time())
        first=guarded(BASE/"guarded-rehearsal",now)
        second=staged(BASE/"live-pilot",now)
        historical=historical_stop()
        no_pilot()
        require(daemon()==initial_daemon and commerce()==initial_commerce,"Commercial runtime changed")
        require(absent(BASE/"live-egress"),"Live egress state changed")
        return {"state":"PRODUCTION_BOOT_MIGRATION_PREFLIGHT_PASS","guarded":first,"staged":second,
                "historical_tables":historical,
                "prior_unit_sha256":hashlib.sha256(old.read_bytes()).hexdigest(),
                "docker":initial_daemon,"commerce":initial_commerce,
                "identity_verified":False,"installation_authorized":False,"late_create_excluded":False}


if __name__=="__main__":
    print(json.dumps(inspect_production(),sort_keys=True))
