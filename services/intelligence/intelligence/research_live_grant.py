"""Durable one-shot grant intent for the independent kernel egress guard.

This module records authorization consumption, not authorization itself.
It cannot open traffic. The trusted lifecycle controller must hold the
exclusive lifecycle lock, verify the fixed approved scope and independently
supervise the kernel lease. Any existing or partial record blocks replay.
"""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from .research_live_kernel_lease import KernelLease, MAX_LEASE_SECONDS

MAX_RECORD=4096


def consume_grant(root,lease,*,until,clock=time.time):
    """Persist a unique grant claim before handing back the lease payload.

    root must be the private, never-recreated per-run state directory.
    No deletion or retry API. Callers must deduct command latency from the
    grant deadline and independently verify actual kernel expiry.
    """
    if os.geteuid()!=0 or type(lease) is not KernelLease or type(until) is not int:
        raise ValueError("Trusted one-shot grant controller required")
    if not isinstance(root,Path) or not root.is_absolute() or root.name!=lease.binding.run:
        raise ValueError("Exact per-run state required")
    info=root.lstat()
    if (root.resolve()!=root or not stat.S_ISDIR(info.st_mode)
            or info.st_uid!=0 or info.st_gid!=0 or stat.S_IMODE(info.st_mode)!=0o700):
        raise ValueError("Private run state required")
    now=int(clock())
    if not 0<until-now<=MAX_LEASE_SECONDS:
        raise ValueError("Grant deadline outside bounded window")
    payload=lease.grant_payload(now=now,until=until)
    record={"schema":"bakata-live-egress-grant-v1","binding":asdict(lease.binding),
            "claimed_at":now,"until":until,"payload_sha256":hashlib.sha256(payload).hexdigest()}
    raw=json.dumps(record,sort_keys=True,separators=(",",":")).encode("ascii")
    if len(raw)>MAX_RECORD:
        raise ValueError("Grant record exceeds bound")
    dirfd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        s=os.fstat(dirfd)
        if (s.st_dev,s.st_ino)!=(info.st_dev,info.st_ino):
            raise ValueError("Run directory identity changed")
        fd=os.open("egress-grant.claim",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                   0o600,dir_fd=dirfd)
        with os.fdopen(fd,"wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(dirfd)
        # If persistence consumed clock budget, fail closed and retain claim.
        if int(clock())!=now:
            raise RuntimeError("Grant timing changed; claim retained, do not retry")
        return payload
    finally:
        os.close(dirfd)
