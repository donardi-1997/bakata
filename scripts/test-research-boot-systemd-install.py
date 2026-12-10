#!/usr/bin/env python3
"""Real systemd transaction rehearsal, restricted to disposable hosted CI.

Never run this entry point on a commercial host. No daemon restart, firewall
removal, live identity, research state creation or capture is permitted.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from research_boot_release_package import NAMES, ROOT, atomic, snapshot, syncdir, verify, sha

UNITS=Path("/etc/systemd/system")
STATE=Path("/var/lib/bakata-research")
EVIDENCE=Path("/var/lib/bakata-boot-install-rehearsal")
RELEASE_BASE=Path(ROOT)
LINKS={name:UNITS/("docker.service.requires" if i<2 else "multi-user.target.wants")/name
       for i,name in enumerate(NAMES)}
# Prior-host service kept independent from the packaged boot units.
LEGACY="bakata-live-pilot-recovery.service"
LEGACY_BYTES=b"[Unit]\nDescription=Disposable prior recovery fixture\n[Service]\nType=oneshot\nExecStart=/bin/true\nRemainAfterExit=yes\n[Install]\nWantedBy=multi-user.target\n"


def cmd(*args):
    return subprocess.check_output(args,stderr=subprocess.STDOUT,timeout=40).decode().strip()


def ctl(*args):return cmd("/usr/bin/systemctl",*args)
def state(*args):
    p=subprocess.run(("/usr/bin/systemctl",*args),stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT,timeout=40)
    return p.stdout.decode().strip()


def require(ok,message):
    if not ok:raise RuntimeError(message)


def absent(path):return not path.exists() and not path.is_symlink()


def unit_snapshot(path):
    value=snapshot(path)
    if value is not None:
        st=path.lstat()
        require(st.st_uid==st.st_gid==0,"Non-root unit")
    return value


def link_snapshot(path):
    if absent(path):return None
    require(path.is_symlink() and path.lstat().st_uid==0,"Unexpected enablement path")
    require(path.parent.resolve()==path.parent,"Linked enablement directory")
    target=os.readlink(path)
    require(target==str(UNITS/path.name),"Unexpected enablement target")
    return target


def docker_identity():
    require(ctl("is-active","docker.service")=="active","Docker unavailable")
    require(not cmd("/usr/bin/docker","--host","unix:///var/run/docker.sock","ps","-aq","--filter","label=bakata.pilot.run"),"Pilot resources present")
    require(not cmd("/usr/bin/docker","--host","unix:///var/run/docker.sock","network","ls","-q","--filter","label=bakata.pilot.run"),"Pilot networks present")
    require(absent(STATE),"Research state exists")
    return ctl("show","docker.service","-p","MainPID","-p","InvocationID")


def preflight():
    require(os.geteuid()==0 and os.environ.get("GITHUB_ACTIONS")=="true" and
            os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","Disposable hosted runner required")
    require(absent(EVIDENCE) and absent(RELEASE_BASE) and absent(STATE),"Existing host state")
    for name in NAMES:
        require(absent(UNITS/name) and absent(LINKS[name]) and
                ctl("show",name,"-p","LoadState","--value")=="not-found","Existing Bakatá unit")
    require(not cmd("/usr/bin/docker","ps","-aq"),"Existing containers")
    return docker_identity()


def stage(files,commit):
    release=RELEASE_BASE/commit
    if absent(release):
        RELEASE_BASE.mkdir(parents=True,mode=0o700,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".stage-",dir=RELEASE_BASE) as tmp:
            staging=Path(tmp)/"payload"
            staging.mkdir(mode=0o700)
            for p,raw in sorted(files.items()):
                if p.startswith("release/"):atomic(staging/p.removeprefix("release/"),raw,0o400)
            os.rename(staging,release)
            syncdir(RELEASE_BASE)
    expected={p.removeprefix("release/"):raw for p,raw in files.items() if p.startswith("release/")}
    actual={}
    for p in release.rglob("*"):
        require(not p.is_symlink() and p.lstat().st_uid==0,"Release drift")
        if p.is_dir():continue
        require(p.is_file() and p.lstat().st_nlink==1 and stat.S_IMODE(p.stat().st_mode)==0o400,"Release mode drift")
        actual[p.relative_to(release).as_posix()]=p.read_bytes()
    require(actual==expected,"Release contents drift")
    return release


def read_inventory():
    return {name:{"unit":unit_snapshot(UNITS/name),"link":link_snapshot(LINKS[name])} for name in NAMES}


def transaction(files,commit,journal,identity,fail_after=None):
    require(docker_identity()==identity,"Daemon identity changed")
    previous=read_inventory()
    candidate={name:{"unit":{"hex":files["units/"+name].hex(),"mode":0o644},
                     "link":str(UNITS/name)} for name in NAMES}
    record={"schema":"bakata-systemd-rehearsal-v1","commit":commit,"docker":identity,
            "previous":previous,"candidate":candidate}
    require(absent(journal),"Existing journal")
    atomic(journal,json.dumps(record,sort_keys=True).encode(),0o600)
    stage(files,commit)
    for name in NAMES:
        require(unit_snapshot(UNITS/name)==previous[name]["unit"],"Unit drift before write")
        atomic(UNITS/name,files["units/"+name],0o644)
    cmd("/usr/bin/systemd-analyze","verify",*[str(UNITS/n) for n in NAMES],"docker.service","docker.socket")
    for i,name in enumerate(NAMES,1):
        require(link_snapshot(LINKS[name])==previous[name]["link"],"Enablement drift")
        ctl("enable","--no-reload",name)
        require(link_snapshot(LINKS[name])==candidate[name]["link"],"Enablement unconfirmed")
        if fail_after==i:raise InjectedFault("Injected after enable "+str(i))
    ctl("daemon-reload")
    require(read_inventory()==candidate,"Installed inventory mismatch")
    for name in NAMES[:2]:
        for prop in ("Requires","After"):
            require(name in ctl("show","docker.service","-p",prop,"--value").split(),"Docker dependency missing")
    # No research state: guards are safe to invoke; no restart or supplier traffic.
    ctl("start",*NAMES[:2])
    require(docker_identity()==identity,"Docker restarted during install")
    require(ctl("is-active",LEGACY)=="active","Prior active service lost")
    # Recovery can be restarted and stopped safely; the stop units cannot,
    # because docker.service Requires them and stopping them stops Docker.
    ctl("restart",NAMES[2])
    require(state("is-active",NAMES[2])!="activating","Recovery unit did not settle")
    ctl("stop",NAMES[2])
    require(docker_identity()==identity,"Docker restarted during recovery lifecycle")
    for name in NAMES[:2]:
        require(name in ctl("show","docker.service","-p","Requires","--value").split(),
                "Docker does not require the boot stop")
        require(name in ctl("show","docker.service","-p","After","--value").split(),
                "Boot stop is not ordered before Docker")
    print("REAL_SYSTEMD_GUARD_RECOVERY_TOPOLOGY_PASS",flush=True)
    print("REAL_SYSTEMD_INSTALL_PASS",flush=True)


class InjectedFault(RuntimeError):pass


def rollback(journal,identity):
    require(docker_identity()==identity,"Rollback blocked: state/daemon changed")
    require(journal.lstat().st_uid==0 and stat.S_IMODE(journal.stat().st_mode)==0o600 and
            not journal.is_symlink(),"Journal metadata mismatch")
    record=json.loads(journal.read_text())
    require(record["schema"]=="bakata-systemd-rehearsal-v1" and record["docker"]==identity,"Journal mismatch")
    previous,candidate=record["previous"],record["candidate"]
    current=read_inventory()
    # All checks before any change; accept only exact old or new per field.
    for name in NAMES:
        for field in ("unit","link"):
            require(current[name][field] in (previous[name][field],candidate[name][field]),"Rollback refused: drift")
    for name in NAMES:
        link=LINKS[name]
        if previous[name]["link"] is None and current[name]["link"] is not None:
            link.unlink()
            syncdir(link.parent)
        elif previous[name]["link"] is not None:
            require(current[name]["link"]==previous[name]["link"],"Prior enablement lost")
    for name in NAMES:
        path=UNITS/name
        old=previous[name]["unit"]
        if old is None:
            path.unlink(missing_ok=True)
            syncdir(path.parent)
        else:atomic(path,bytes.fromhex(old["hex"]),old["mode"])
    ctl("daemon-reload")
    require(read_inventory()==previous,"Rollback inventory mismatch")
    require(docker_identity()==identity,"Docker restarted during rollback")
    require(ctl("is-active",LEGACY)=="active","Prior service no longer active")
    for name in NAMES[:2]:
        require(name not in ctl("show","docker.service","-p","Requires","--value").split(),"New dependency remained")
    print("REAL_SYSTEMD_ROLLBACK_PASS",journal.name,flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--commit",required=True)
    parser.add_argument("--package",type=Path,required=True)
    parser.add_argument("--sha256",required=True)
    args=parser.parse_args()
    identity=preflight()
    files=verify(args.package.read_bytes(),args.commit,args.sha256)
    EVIDENCE.mkdir(mode=0o700)
    atomic(UNITS/LEGACY,LEGACY_BYTES,0o640)
    ctl("enable",LEGACY)
    ctl("start",LEGACY)
    legacy_original=unit_snapshot(UNITS/LEGACY)
    original=read_inventory()
    for fault in (*range(1,len(NAMES)+1),None):
        journal=EVIDENCE/("success.json" if fault is None else "fault-"+str(fault)+".json")
        try:transaction(files,args.commit,journal,identity,fault)
        except InjectedFault:
            require(fault is not None,"Unexpected fault")
        else:require(fault is None,"Fault was not injected")
        if fault is None:
            path=UNITS/NAMES[0]
            atomic(path,b"# unrelated drift\n",0o644)
            before=read_inventory()
            try:rollback(journal,identity)
            except RuntimeError as exc:require("Rollback refused: drift" in str(exc),"Unexpected refusal")
            else:raise RuntimeError("Drift accepted")
            require(read_inventory()==before,"Rollback mutated drifted inventory")
            atomic(path,files["units/"+NAMES[0]],0o644)
            print("REAL_SYSTEMD_ROLLBACK_DRIFT_REFUSED",flush=True)
        rollback(journal,identity)
        rollback(journal,identity)
        require(read_inventory()==original,"Original inventory changed")
    # Remove only the known synthetic prior unit so the existing admission test
    # can run on the same runner. Retain versioned release and journals.
    ctl("stop",LEGACY)
    ctl("disable",LEGACY)
    require(unit_snapshot(UNITS/LEGACY)==legacy_original,"Fixture drift")
    (UNITS/LEGACY).unlink()
    syncdir(UNITS)
    ctl("daemon-reload")
    require(all(absent(UNITS/n) and absent(LINKS[n]) for n in NAMES),"Residual units")
    require(docker_identity()==identity,"Docker identity changed")
    print("REAL_SYSTEMD_INSTALL_ROLLBACK_REHEARSAL_PASS",flush=True)


if __name__=="__main__":main()
