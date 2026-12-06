"""Cleanup-only host recovery for an interrupted live catalog pilot.

Never launches a coordinator, obtains a credential, or changes a ledger.
The future provisioner must durably publish the exact binding before start.
"""
from dataclasses import asdict, fields
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys

from .research_live_launcher import RuntimeBinding
from .research_live_supervisor import DockerRuntime

STATE = Path("/var/lib/bakata-research/live-pilot")
MAX_MANIFEST = 8192


def _directory(path, uid, gid, mode):
    s = path.lstat()
    if (path.resolve()!=path or not stat.S_ISDIR(s.st_mode)
            or s.st_uid!=uid or s.st_gid!=gid or stat.S_IMODE(s.st_mode)!=mode):
        raise ValueError("Private recovery directory mismatch")


def load_binding(state):
    _directory(state,0,0,0o700)
    path = state/"current.json"
    try:
        fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as f:
        s = os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1
                or s.st_size>MAX_MANIFEST):
            raise ValueError("Recovery manifest metadata mismatch")
        raw = f.read(MAX_MANIFEST+1)
    if len(raw)>MAX_MANIFEST:
        raise ValueError("Recovery manifest too large")
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:
                raise ValueError("Duplicate recovery manifest key")
            result[k]=v
        return result
    record = json.loads(raw,object_pairs_hook=unique)
    if not isinstance(record,dict) or set(record)!={"schema","binding"} or record["schema"]!="bakata-live-recovery-v1":
        raise ValueError("Unknown recovery manifest")
    data=record["binding"]
    if not isinstance(data,dict) or set(data)!={f.name for f in fields(RuntimeBinding)}:
        raise ValueError("Incomplete runtime binding")
    if any(not isinstance(v,str) for k,v in data.items() if k!="until"):
        raise ValueError("Invalid runtime binding")
    data["root"]=Path(data["root"])
    data["client_pki"]=Path(data["client_pki"])
    binding=RuntimeBinding(**data)
    _validate_storage(state,binding)
    return binding


def _validate_storage(state,binding):
    if (binding.root!=state/"runs"/binding.run
            or binding.client_pki.parent.parent!=binding.root
            or binding.client_pki.name!="client"
            or not re.fullmatch(r"pki-[A-Za-z0-9_-]+",binding.client_pki.parent.name)):
        raise ValueError("Unexpected recovery storage location")


def persist_binding(state,binding):
    """One-time durable publication before any runtime start.

    Caller must hold the lifecycle lock throughout provisioning/execution.
    A partial publication blocks recovery and must not authorize a start.
    Existing manifests are never replaced, even for a different run.
    """
    if os.geteuid()!=0 or type(binding) is not RuntimeBinding:
        raise ValueError("Trusted binding publication required")
    _directory(state,0,0,0o700)
    _directory(state/"runs",0,0,0o700)
    _validate_storage(state,binding)
    _directory(binding.root,0,0,0o700)
    data=asdict(binding)
    for key in ("root","client_pki"):
        data[key]=str(data[key])
    raw=json.dumps({"schema":"bakata-live-recovery-v1","binding":data},
                   sort_keys=True,separators=(",",":")).encode()
    if len(raw)>MAX_MANIFEST:
        raise ValueError("Manifest too large")
    fd=os.open(state/"current.json",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    _sync_directory(state)


def _remove_file(path,uid,gid,mode):
    try:
        s=path.lstat()
    except FileNotFoundError:
        return
    if (path.resolve()!=path or not stat.S_ISREG(s.st_mode) or s.st_nlink!=1
            or s.st_uid!=uid or s.st_gid!=gid or stat.S_IMODE(s.st_mode)!=mode):
        raise ValueError("Unexpected private file identity")
    path.unlink()


def _sync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def cleanup_private_files(binding):
    # The manifest is trusted root-owned metadata. Never recurse or follow
    # links. Preserve the ledger, archive and every unknown file.
    root=binding.root
    if not root.exists() and not root.is_symlink():
        raise ValueError("Durable pilot root missing")
    _directory(root.parent,0,0,0o700)
    _directory(root,0,0,0o700)
    pki=binding.client_pki.parent
    if pki.exists() or pki.is_symlink():
        _directory(pki,0,0,0o700)
        for role,gid,files in (
            ("client",33,("ca.pem","client.pem","client.key")),
            ("server",65534,("ca.pem","server.pem","server.key","client-sha256"))):
            dest=pki/role
            if not dest.exists() and not dest.is_symlink():
                continue
            _directory(dest,0,gid,0o750)
            for name in files:
                _remove_file(dest/name,0,gid,0o440)
            _sync_directory(dest)
            dest.rmdir()  # fails if unknown data is present
            _sync_directory(pki)
        pki.rmdir()
    _remove_file(root/"db-password",33,33,0o400)
    _sync_directory(root)


def recover(binding, runtime, *, cleanup=cleanup_private_files):
    """Idempotent reconciliation; no deletion of files before absence proof."""
    failures=[]
    for role,action in (
        ("proxy",lambda:runtime.remove_fixed("proxy")),
        ("workers",runtime.remove_workers),
        ("database",lambda:runtime.remove_fixed("database")),
        ("inventory",runtime.confirm_absent)):
        try:
            action()
        except Exception:
            failures.append(role)
    if failures:
        raise RuntimeError("Recovery unconfirmed: "+",".join(failures))
    cleanup(binding)
    runtime.confirm_absent()
    return {"state":"reconciled","containers":"absent",
            "known_private_files":"removed","ledger":"preserved",
            "volumes":"not-verified","networks":"not-verified"}


def main():
    # No arguments, no arbitrary paths, no activation. Called only after
    # the pilot cgroup stopped or at boot before new pilot provisioning.
    if len(sys.argv)!=1 or os.geteuid()!=0:
        raise ValueError("Trusted cleanup-only invocation required")
    _directory(STATE,0,0,0o700)
    fd=os.open(STATE/"lifecycle.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        s=os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1):
            raise ValueError("Recovery lock metadata mismatch")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        binding=load_binding(STATE)
        # Local import avoids a circular dependency with the staged provisioner.
        from .research_live_staged_recovery import load_intent, recover_staged
        from .research_live_staging import StageDocker
        intent=load_intent(STATE)
        if intent is not None:
            plan,review=intent
            print(json.dumps(recover_staged(plan,review,binding,StageDocker(plan)),sort_keys=True))
            return
        if binding is None:
            if (STATE/"staged-claim").exists() or (STATE/"staged-claim").is_symlink():
                raise ValueError("Incomplete staged preparation requires reconciliation")
            print('{"state":"no-manifest"}')
            return
        # Keep the manifest: it is evidence and must not permit replay.
        print(json.dumps(recover(binding,DockerRuntime(binding)),sort_keys=True))
    finally:
        os.close(fd)


if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Pilot recovery blocked or uncertain; manual reconciliation required",file=sys.stderr)
        raise SystemExit(1) from None
