"""Recovery of synthetic staged resources, including pre-manifest crashes.

Cleanup only, under the same exclusive lifecycle lock, after the creator
has stopped. No start, credential retrieval, retry or provider access.
"""
import hashlib
import json
import os
from pathlib import Path
import stat

from .research_live_recovery import _directory, cleanup_private_files
from .research_live_staging import StagedPlan, StageDocker, ID, teardown


def load_intent(state):
    _directory(state,0,0,0o700)
    try:
        fd=os.open(state/"staged-intent.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_gid!=0
                or stat.S_IMODE(info.st_mode)!=0o600 or info.st_nlink!=1
                or info.st_size>8192):
            raise ValueError("Staged intent metadata mismatch")
        raw=f.read(8193)
    if len(raw)>8192:
        raise ValueError("Staged intent too large")
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d:
                raise ValueError("Duplicate staged intent key")
            d[k]=v
        return d
    record=json.loads(raw,object_pairs_hook=unique)
    keys={"schema","run","until","worker_image","database_image","proxy_image","root","client_pki"}
    if (not isinstance(record,dict) or set(record)!=keys
            or record["schema"]!="bakata-synthetic-staged-v2"
            or any(not isinstance(v,str) for k,v in record.items() if k!="until")):
        raise ValueError("Unknown staged intent")
    args={k:v for k,v in record.items() if k!="schema"}
    args["root"]=Path(args["root"])
    args["client_pki"]=Path(args["client_pki"])
    plan=StagedPlan(**args)
    if plan.root!=state/"runs"/plan.run:
        raise ValueError("Staged intent storage mismatch")
    _directory(state/"runs",0,0,0o700)
    _directory(plan.root,0,0,0o700)
    return plan,hashlib.sha256(raw).hexdigest()


def _inventory(docker,kind):
    args=[kind,"ls","--no-trunc","--quiet"]
    if kind=="container":
        args.append("--all")
    args+=["--filter","label=bakata.pilot.run="+docker.plan.run]
    ids=docker.call(args).splitlines()
    if len(ids)!=len(set(ids)) or any(not ID.fullmatch(i) for i in ids):
        raise ValueError("Ambiguous staged inventory")
    return set(ids)


def _owned(docker,kind):
    result={}
    for ident in sorted(_inventory(docker,kind)):
        obj=docker.inspect(kind,ident)
        labels=(obj["Labels"] if kind=="network" else obj["Config"]["Labels"]) or {}
        role=labels.get("bakata.pilot.role")
        allowed=("private","egress") if kind=="network" else ("proxy","database")
        if role not in allowed or role in result:
            raise ValueError("Unexpected or duplicate staged role")
        docker.verify(kind,ident,role)
        if kind=="container" and obj["Name"]!="/"+docker.plan.run+"-"+role:
            raise ValueError("Staged container name mismatch")
        result[role]=ident
    return result


def recover_staged(plan,review,binding,docker):
    """Reconcile stopped pre-manifest resources or exact published binding.

    The creator must be stopped and Docker operations quiescent. A clean
    inventory is a point-in-time observation, not proof against late creates.
    """
    if type(plan) is not StagedPlan or docker.plan!=plan:
        raise ValueError("Exact staged recovery required")
    if binding is not None:
        expected=(plan.run,plan.until,plan.worker_image,plan.database_image,
                  plan.proxy_image,plan.root,plan.client_pki,review)
        actual=(binding.run,binding.until,binding.worker_image,binding.database_image,
                binding.proxy_image,binding.root,binding.client_pki,binding.network_review_sha256)
        if actual!=expected:
            raise ValueError("Intent and published binding disagree")
        teardown(binding,docker)
    else:
        # Inventory all candidates before any mutation. Pre-manifest workers
        # or running containers are invalid: never guess ownership.
        containers=_owned(docker,"container")
        networks=_owned(docker,"network")
        failures=[]
        for role in ("proxy","database"):
            ident=containers.get(role)
            if ident is None:
                continue
            try:
                obj=docker.verify("container",ident,role)
                if obj["Name"]!="/"+plan.run+"-"+role:
                    raise ValueError("Staged identity changed")
                if docker.call(["container","rm",ident])!=ident:
                    raise RuntimeError("Orphan removal unconfirmed")
            except Exception:
                failures.append(role)
        if failures or _inventory(docker,"container"):
            raise RuntimeError("Staged orphan container cleanup unconfirmed")
        for role in ("egress","private"):
            if role in networks:
                try:
                    docker.remove_network(networks[role],role)
                except Exception:
                    failures.append(role)
        if failures:
            raise RuntimeError("Staged orphan network cleanup unconfirmed")
    if _inventory(docker,"container") or _inventory(docker,"network"):
        raise RuntimeError("Staged residual resources")
    cleanup_private_files(plan)
    if _inventory(docker,"container") or _inventory(docker,"network"):
        raise RuntimeError("Late staged resources; recovery uncertain")
    return {"state":"staged-reconciled","containers":"absent","networks":"absent",
            "ledger":"preserved","known_private_files":"removed",
            "late_create_excluded":False,"provider_calls":0}
