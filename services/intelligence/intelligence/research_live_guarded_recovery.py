"""Cleanup-only recovery for the guarded deny-only rehearsal.

The service cgroup must be stopped before calling recover under its lock.
An independent scoped permanent stop survives every cleanup outcome.
Never infer that empty Docker inventory proves no late Docker API create.
"""
from dataclasses import fields
import hashlib
import json
import os
from pathlib import Path
import stat

from .research_live_egress import EgressBinding
from .research_live_shape import ShapePlan,ShapeDocker
from .research_live_stop import EmergencyStop,load_intent as load_stop
from .research_live_recovery import _directory,load_binding,cleanup_private_files
from .research_live_supervisor import DockerRuntime

STATE=Path("/var/lib/bakata-research/guarded-rehearsal")


def load_shape(state):
    _directory(state,0,0,0o700)
    try:
        fd=os.open(state/"shape-intent.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
                or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1
                or not 0<s.st_size<=8192):
            raise ValueError("Shape intent metadata mismatch")
        raw=f.read(8193)
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:raise ValueError("Duplicate shape intent key")
            result[k]=v
        return result
    record=json.loads(raw,object_pairs_hook=unique)
    if set(record)!={"schema","plan"} or record["schema"]!="bakata-live-shape-denied-v1":
        raise ValueError("Unexpected shape schema")
    data=record["plan"]
    if not isinstance(data,dict) or set(data)!={f.name for f in fields(ShapePlan)}:
        raise ValueError("Incomplete shape plan")
    data["boundary"]=EgressBinding(**data["boundary"])
    for k in ("root","client_pki"):data[k]=Path(data[k])
    plan=ShapePlan(**data)
    if not plan.guarded_proxy or plan.root!=state/"runs"/plan.run:
        raise ValueError("Unexpected guarded shape scope")
    _directory(plan.root.parent,0,0,0o700)
    _directory(plan.root,0,0,0o700)
    return plan,hashlib.sha256(raw).hexdigest()


def recover_guarded(state):
    # Independent stop first, even when shape intent is partial or corrupt.
    boundary=load_stop(state/"stop")
    stop=EmergencyStop(boundary)
    stop.close()
    result=load_shape(state)
    binding=load_binding(state)
    if result is None:
        if binding is not None:raise ValueError("Binding without shape intent")
        # No creator may run before a durable shape intent. Preserve any
        # pre-intent private material for explicit reconciliation.
        return {"state":"stopped-before-shape","guard_retained":True,
                "late_create_excluded":False,"private_files":"not-reconciled"}
    plan,review=result
    if plan.boundary!=boundary:raise ValueError("Emergency intent mismatch")
    docker=ShapeDocker(plan)
    if binding is not None:
        expected=(plan.run,plan.until,plan.worker_image,plan.database_image,
                  plan.proxy_image,plan.root,plan.client_pki,review)
        actual=(binding.run,binding.until,binding.worker_image,binding.database_image,
                binding.proxy_image,binding.root,binding.client_pki,binding.network_review_sha256)
        if actual!=expected:raise ValueError("Shape binding mismatch")
        runtime=DockerRuntime(binding,docker.command)
        # Reject foreign/duplicate resources before removing any.
        for ident in docker.inventory("container"):
            obj=docker.inspect("container",ident)
            role=obj["Config"]["Labels"].get("bakata.pilot.role")
            if role not in ("proxy","database","worker"):raise ValueError("Unknown role")
            runtime._inspect(ident,role)
        for ident in docker.inventory("network"):
            role=docker.inspect("network",ident)["Labels"].get("bakata.pilot.role")
            if role not in ("private","egress") or ident!=getattr(binding,role+"_network"):
                raise ValueError("Unknown network")
            docker.verify("network",ident,role)
        runtime.remove_fixed("proxy")
        runtime.remove_workers()
        runtime.remove_fixed("database")
        runtime.confirm_absent()
    # Pre-binding only exact stopped resources are admissible. The same
    # cleanup removes now-empty networks after published container teardown.
    docker.cleanup_stopped()
    if docker.inventory("container") or docker.inventory("network"):
        raise RuntimeError("Guarded resources remain")
    cleanup_private_files(plan)
    if docker.inventory("container") or docker.inventory("network"):
        raise RuntimeError("Late guarded resources")
    stop.verify()
    # Retain normal deny rules too. No automatic replay or firewall removal.
    return {"state":"guarded-reconciled","containers":"absent","networks":"absent",
            "guard_retained":True,"late_create_excluded":False,"ledger":"preserved",
            "provider_calls":0}
