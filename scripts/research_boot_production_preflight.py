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
from intelligence.research_live_historical_stop import production as historical_stop, ENTRIES as HISTORICAL_STOPS

from intelligence.production_host import verify as verify_production_host

import bakata_prod_upstream as upstream

BASE=Path("/var/lib/bakata-research")
UNITS=("bakata-guarded-boot-stop.service","bakata-live-egress-stop.service",
       "bakata-guarded-boot-recovery.service")
OLD="bakata-live-pilot-recovery.service"
DOCKER=("/usr/bin/docker","--host","unix:///var/run/docker.sock")
COMMERCIAL=("bakata-wordpress-1","bakata-db-1")
RELEASES=Path("/srv/bakata/releases")
PURPOSE="isolated-wp-recovery"
NFT="/usr/sbin/nft"


def require(condition,reason):
    if not condition:raise ValueError(reason)


def command(*args):
    return subprocess.check_output(args,stderr=subprocess.DEVNULL,timeout=15).decode().strip()


def absent(p):return not os.path.lexists(p)


def tolerant(*args):
    """Read-only status query whose documented non-zero state is data, not failure."""
    p=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15)
    return p.stdout.decode().strip()


def classify_units(states):
    """Pure boot-unit policy: only the census egress stop may pre-exist, inert.

    It is a stop-only unit installed by the inactive census release. It must be
    inactive, not enabled and root-custodied; the migration units must be absent.
    """
    require(isinstance(states,dict) and set(states)==set(UNITS),"Boot unit inventory mismatch")
    for name in UNITS:
        row=states[name]
        require(isinstance(row,dict) and row.get("load") in ("loaded","not-found"),
                "Boot unit state invalid")
        if name=="bakata-live-egress-stop.service":
            if row["load"]=="not-found":
                continue
            require(row.get("active")=="inactive","Boot egress stop must be inactive")
            require(row.get("enabled")!="enabled","Boot egress stop must not be enabled")
            require(isinstance(row.get("sha256"),str) and len(row["sha256"])==64,
                    "Boot egress unit digest missing")
        else:
            require(row["load"]=="not-found","Unexpected existing boot unit")
    return {name:dict(states[name]) for name in sorted(states)}


def unit_states():
    """Raw observation; post-install validation must not apply migration policy."""
    states={}
    for name in UNITS:
        states[name]={"load":command("/usr/bin/systemctl","show",name,"-p","LoadState","--value"),
                      "active":command("/usr/bin/systemctl","show",name,"-p","ActiveState","--value")}
        if name=="bakata-live-egress-stop.service" and states[name]["load"]!="not-found":
            states[name]["enabled"]=tolerant("/usr/bin/systemctl","is-enabled",name)
            fragment=Path(command("/usr/bin/systemctl","show",name,"-p","FragmentPath","--value"))
            s=fragment.lstat()
            require(fragment.resolve()==fragment and stat.S_ISREG(s.st_mode) and s.st_nlink==1
                    and s.st_uid==0 and stat.S_IMODE(s.st_mode) in (0o600,0o644)
                    and 0<s.st_size<=8192,"Boot egress unit custody")
            states[name]["sha256"]=hashlib.sha256(fragment.read_bytes()).hexdigest()
    return states


def boot_units():
    return classify_units(unit_states())


def prior_recovery():
    """Legacy pilot recovery stays exact when present; its absence is clean install."""
    old=Path("/etc/systemd/system")/OLD
    link=Path("/etc/systemd/system/multi-user.target.wants")/OLD
    if absent(old):
        require(absent(link),"Prior recovery enablement without unit")
        return {"state":"absent-clean-host"}
    s=old.lstat()
    require(old.resolve()==old and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and
            s.st_uid==s.st_gid==0 and stat.S_IMODE(s.st_mode) in (0o600,0o644) and 0<s.st_size<=8192,
            "Prior unit metadata mismatch")
    require(command("/usr/bin/systemctl","is-enabled",OLD)=="enabled","Prior recovery not enabled")
    require(command("/usr/bin/systemctl","is-active",OLD)=="active","Prior recovery not active")
    require(link.is_symlink() and link.resolve()==old and link.lstat().st_uid==0,
            "Prior enablement link mismatch")
    return {"state":"legacy-active","sha256":digest(old)}


def research_state():
    """Pure state policy: exact prior pair, or a first install with no stop residue."""
    guarded,staged=BASE/"guarded-rehearsal",BASE/"live-pilot"
    present=(os.path.lexists(guarded),os.path.lexists(staged))
    require(present in ((True,True),(False,False)),"Ambiguous research boot state")
    if present[0]:
        return "reconcile"
    for state,_,_,_ in HISTORICAL_STOPS:
        require(absent(state),"Historical stop intent without boot state")
    return "first-install"


def historical_tables():
    rows=[line.split() for line in command(NFT,"list","tables").splitlines()]
    tables=[row[-1] for row in rows if len(row)==3 and row[:2]==["table","inet"]]
    # EmergencyStop tables are bk_stop_* (research_live_stop), which the
    # bk- prefix alone does not exclude; both are orphan residue here.
    require(not any(name.startswith(("bk-","bk_stop_")) for name in tables),"Historical stop tables remain")
    return tables


def release_from_admission(admission):
    """Release directory bound to an already-verified reader admission.

    The caller obtains ``admission`` from ``reader_admission.verify()``
    (services/intelligence/intelligence/reader_admission.py:116-120), which
    pin-checks the manifest bytes through ``composite_runtime.verify()``
    (composite_runtime.py:87-93) before this pure selector receives the
    resulting release path. Keeping that verification in the caller is what
    lets ``select_commerce`` stay a pure function of synthetic rows/objects.
    """
    try:
        manifest=Path(admission["composite_runtime"]["manifest"])
    except (AttributeError,KeyError,TypeError):
        raise ValueError("Admitted composite release outside custody") from None
    require(manifest.name==upstream.MANIFEST and manifest.parent.parent==RELEASES
            and upstream.RELEASE_NAME.fullmatch(manifest.parent.name),
            "Admitted composite release outside custody")
    return manifest.parent


def _require_admitted_release(value):
    require(isinstance(value,(str,Path)),"Admitted composite release outside custody")
    release=Path(value)
    require(release.is_absolute() and release.parent==RELEASES
            and upstream.RELEASE_NAME.fullmatch(release.name),
            "Admitted composite release outside custody")
    return release


def _require_isolated_ports(row,label):
    """Composite containers publish nothing and were created on the primary.

    A PortBindings-only check misses PublishAllPorts (Docker then
    publishes every exposed port) and a populated NetworkSettings.Ports.
    NetworkMode is pinned to the primary network name, the contract
    already enforced for this runtime by bakata_prod_upstream.resolve()
    (``row["network"] == NETWORK``, sourced from .HostConfig.NetworkMode)
    and by bakata_prod_runtime_adapter._validate() (NetworkMode ==
    self.network). host/none/default/bridge/container:<id> are therefore
    inconsistent with the exact endpoint attachments verified here.
    """
    host=row.get("HostConfig") or {}
    settings=row.get("NetworkSettings") or {}
    require(isinstance(host,dict) and isinstance(settings,dict)
            and not host.get("PortBindings")
            and host.get("PublishAllPorts") is not True
            and not settings.get("Ports"),
            "Composite "+label+" publishes ports")
    require(host.get("NetworkMode")==upstream.NETWORK,
            "Composite "+label+" network mode mismatch")


def _endpoint_aliases(binding):
    require(isinstance(binding,dict),"Composite runtime network mismatch")
    aliases=binding.get("Aliases")
    if aliases is None:return []
    require(isinstance(aliases,list),"Composite runtime network mismatch")
    normalized=[]
    for alias in aliases:
        require(isinstance(alias,str) and alias.strip("/"),
                "Composite runtime network mismatch")
        normalized.append(alias.strip("/").lower())
    require(len(set(normalized))==len(normalized),
            "Composite runtime network mismatch")
    return normalized


def _container_identities(row):
    name=str(row.get("Name") or "").lstrip("/").lower()
    ident=str(row.get("Id") or "").lower()
    return {value for value in (name,ident,ident[:12]) if value}


def _require_unambiguous_aliases(wp,db,wp_networks,db_networks):
    """WP/DB endpoint aliases must never name the other container.

    Docker's automatic aliases (the container's own name and short ID)
    stay legitimate on its own endpoints. An alias equal to the other
    container's name, short or long ID, or any of its aliases would make
    DNS resolution ambiguous, as would a duplicated alias within one
    endpoint. Comparison is case-insensitive, as DNS names are.
    """
    wp_aliases=set()
    for binding in wp_networks.values():
        wp_aliases.update(_endpoint_aliases(binding))
    db_aliases=set()
    for binding in db_networks.values():
        db_aliases.update(_endpoint_aliases(binding))
    require(wp_aliases.isdisjoint(db_aliases)
            and wp_aliases.isdisjoint(_container_identities(db))
            and db_aliases.isdisjoint(_container_identities(wp)),
            "Composite runtime network mismatch")


def select_commerce(rows,networks=None,admitted_release=None):
    """Pure: exact legacy pair or the verified composite runtime; never a mix.

    Composite selection additionally requires the inspected network objects
    (``networks`` by name) and the admitted release directory verified by
    the caller; legacy precedence is unchanged and ignores both.
    """
    require(isinstance(rows,list) and rows,"Commercial runtime unavailable")
    named={row["Name"].lstrip("/"):row for row in rows}
    legacy={name:named[name] for name in COMMERCIAL if name in named}
    if legacy:
        require(set(legacy)==set(COMMERCIAL),"Partial legacy commercial runtime")
        for name,row in legacy.items():
            require(row["State"]["Running"] is True,"Commercial container not running")
            require(row["State"].get("Health",{}).get("Status")=="healthy",
                    "Commercial health not confirmed")
        return {"mode":"legacy","containers":{name:{"id":legacy[name]["Id"],
                "started_at":legacy[name]["State"]["StartedAt"]} for name in COMMERCIAL}}
    # D1 efectiva: the composite consumer is identified by its mounts, not
    # by the bakata.purpose label, which the deployed cutover runtime does
    # not carry. Unlike the earlier D1, generic binds and network names no
    # longer suffice: the caller must supply the inspected network objects
    # and the release directory of the already-verified composite manifest.
    # Every earlier structural check (unique WP/DB, running, no published
    # ports, RW data volumes, RO code binds, DB only on the primary) remains.
    require(isinstance(networks,dict),"Composite runtime network objects required")
    admitted=_require_admitted_release(admitted_release)
    wp=[row for row in rows
        if any(mount["Destination"]=="/var/www/html" for mount in row.get("Mounts") or [])]
    require(len(wp)==1,"Ambiguous composite WordPress runtime")
    wp=wp[0]
    require(wp["State"]["Running"] is True,"Composite WordPress not running")
    _require_isolated_ports(wp,"WordPress")
    mounts=wp.get("Mounts") or []
    data=[row for row in mounts if row["Destination"]=="/var/www/html"]
    require(len(data)==1 and data[0]["Type"]=="volume" and data[0]["RW"] is True,
            "Composite WordPress data volume mismatch")
    # Exact code mounts are verified below, once the commerce (C1)
    # attachment is known, because the PKI mount is only allowed then.
    db=[row for row in rows if any(mount["Destination"]=="/var/lib/mysql"
                                   for mount in row.get("Mounts") or [])]
    require(len(db)==1 and db[0]["State"]["Running"] is True,
            "Ambiguous composite database runtime")
    db=db[0]
    _require_isolated_ports(db,"database")
    db_data=[row for row in (db.get("Mounts") or []) if row["Destination"]=="/var/lib/mysql"]
    require(len(db_data)==1 and db_data[0]["Type"]=="volume" and db_data[0]["RW"] is True,
            "Composite database data volume mismatch")
    require(wp["Id"]!=db["Id"],"Composite WordPress and database are the same container")
    # Control 4 GB network profile: the database sits only on the primary
    # network, WordPress sits only there or there plus the exact C1 commerce
    # endpoint. Endpoint names alone never suffice: the inspected network
    # objects must be the internal primary (by canonical NetworkID, exact
    # members/subnet/IPAMs) and, when attached, the exact internal C1 object,
    # reconciled through the pure verifiers of bakata_prod_upstream.
    wp_networks=(wp.get("NetworkSettings") or {}).get("Networks") or {}
    db_networks=(db.get("NetworkSettings") or {}).get("Networks") or {}
    require(isinstance(wp_networks,dict) and isinstance(db_networks,dict)
            and len(db_networks)==1,"Composite runtime network mismatch")
    try:
        attached=upstream.require_network_profile(wp_networks)
        require(not upstream.require_network_profile(db_networks),
                "Composite runtime network mismatch")
        require(set(networks)<={upstream.NETWORK,upstream.COMMERCE.network}
                and upstream.NETWORK in networks
                and (upstream.COMMERCE.network in networks)==attached,
                "Composite runtime network mismatch")
        primary_obj=networks[upstream.NETWORK]
        addresses=upstream.require_primary_network(primary_obj,{
            wp["Id"]:(str(wp["Name"]).lstrip("/"),wp_networks.get(upstream.NETWORK)),
            db["Id"]:(str(db["Name"]).lstrip("/"),db_networks.get(upstream.NETWORK)),
        })
        commerce_obj=None
        if attached:
            commerce_obj=networks[upstream.COMMERCE.network]
            upstream.require_commerce_network(commerce_obj)
            upstream.require_commerce_endpoint(
                commerce_obj,wp["Id"],wp_networks[upstream.COMMERCE.network])
            require(set((commerce_obj.get("Containers") or {}).keys())=={wp["Id"]},
                    "Composite runtime network mismatch")
        _require_unambiguous_aliases(wp,db,wp_networks,db_networks)
    except (ValueError,AttributeError,TypeError,KeyError):
        raise ValueError("Composite runtime network mismatch") from None
    # Exact WordPress mounts, mirroring upstream.resolve(): the RW data
    # volume plus RO binds of themes and bakata-core (and optionally
    # woocommerce-mercadopago) from the admitted release, and the C1 PKI
    # mount only when attached to C1. Any other submount, a themes-only or
    # unrelated bind, a bind from another release/root, the releases root
    # itself, or a volume where a RO bind belongs is rejected. Source
    # equality is exact, so ".."/symlink-style spellings cannot pass.
    by_dest={}
    for row in mounts:
        require(row["Destination"] not in by_dest,"Composite WordPress code mount mismatch")
        by_dest[row["Destination"]]=row
    allowed={"/var/www/html"}
    for relative in (*upstream.CODE_MOUNTS,*upstream.OPTIONAL_MOUNTS):
        destination="/var/www/html/"+relative
        if destination not in by_dest:
            require(relative not in upstream.CODE_MOUNTS,
                    "Composite WordPress code mount mismatch")
            continue
        allowed.add(destination)
        row=by_dest[destination]
        if isinstance(row.get("Source"),str) and Path(row["Source"])==RELEASES:
            raise ValueError("Composite WordPress release outside custody")
        require(row["Type"]=="bind" and row["RW"] is False
                and row.get("Source")==str(admitted/relative),
                "Composite WordPress code mount mismatch")
    require((upstream.COMMERCE.mount_target in by_dest)==attached,
            "Composite WordPress code mount mismatch")
    if attached:
        allowed.add(upstream.COMMERCE.mount_target)
        try:
            upstream.require_commerce_mount(by_dest[upstream.COMMERCE.mount_target])
        except (ValueError,AttributeError,TypeError):
            raise ValueError("Composite WordPress code mount mismatch") from None
    require(set(by_dest)==allowed,"Composite WordPress code mount mismatch")
    endpoints={upstream.NETWORK:{"wp":str(addresses[0]),"db":str(addresses[1])}}
    if attached:
        endpoints[upstream.COMMERCE.network]={"wp":upstream.COMMERCE.address}
    return {"mode":"composite","release":admitted.name,"release_root":str(admitted),
            "network_id":primary_obj["Id"],
            "commerce_network_id":commerce_obj["Id"] if attached else None,
            "endpoints":endpoints,
            "wp":{"id":wp["Id"],"name":wp["Name"],"started_at":wp["State"]["StartedAt"]},
            "db":{"id":db["Id"],"name":db["Name"],"started_at":db["State"]["StartedAt"]}}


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


def commerce(*,admitted_release=None):
    """Fresh complete commerce reading: containers, network objects, release.

    Legacy precedence is preserved before any admission/network reading.
    For the composite runtime the inspected primary network object (and the
    C1 object when a candidate references it) are fetched by name, and the
    admitted release is the one bound to the manifest verified through
    ``reader_admission.verify()`` unless the caller already verified it in
    this same reading (``inspect_production``). The release must also be
    the target of the ``/srv/bakata/current`` pointer
    (``upstream.resolve_release()``); divergence is drift, never a choice.
    Nothing is cached between calls, so a B5 post-install reading cannot
    reuse a B4 observation as its snapshot.
    """
    ids=command(*DOCKER,"container","ls","-q","--no-trunc").split()
    require(ids,"Commercial runtime unavailable")
    rows=[]
    for ident in ids:
        obj=json.loads(command(*DOCKER,"container","inspect",ident))
        require(len(obj)==1,"Commercial identity mismatch")
        rows.append(obj[0])
    # Legacy precedence, exactly as in select_commerce: any legacy name
    # routes to the legacy/partial-legacy decision without admission reads.
    if any(str(row.get("Name","")).lstrip("/") in COMMERCIAL for row in rows):
        return select_commerce(rows)
    if admitted_release is None:
        from intelligence.reader_admission import verify as verify_reader_admission
        admitted_release=release_from_admission(verify_reader_admission())
    admitted=_require_admitted_release(admitted_release)
    require(upstream.resolve_release()==admitted,
            "Admitted composite release differs from current pointer")
    candidates={upstream.NETWORK}
    if any(upstream.COMMERCE.network in ((row.get("NetworkSettings") or {}).get("Networks") or {})
           for row in rows):
        candidates.add(upstream.COMMERCE.network)
    networks={}
    for name in sorted(candidates):
        obj=json.loads(command(*DOCKER,"network","inspect",name))
        require(len(obj)==1,"Ambiguous commercial network")
        networks[name]=obj[0]
    return select_commerce(rows,networks=networks,admitted_release=admitted)


def no_pilot():
    for args in (("container","ls","-aq"),("network","ls","-q")):
        require(not command(*DOCKER,*args,"--filter","label=bakata.pilot.run"),"Pilot resources remain")


def inspect_production():
    require(os.geteuid()==0,"Exact production host required")
    verify_production_host()
    from intelligence.reader_admission import verify as verify_reader_admission
    # The verified admission is consumed here (not discarded): its manifest
    # release binds both commerce readings below. See release_from_admission.
    admitted=release_from_admission(verify_reader_admission())
    _directory(BASE,0,0,0o700)
    require(absent(BASE/"live-egress"),"Unexpected live egress state")
    require(absent(Path("/opt/bakata/research-boot")),"Release root already exists; review separately")
    units=boot_units()
    prior=prior_recovery()
    for name in ("bakata-guarded-rehearsal.service","bakata-staged-pilot.service"):
        require(command("/usr/bin/systemctl","show",name,"-p","ActiveState","--value")=="inactive",
                "Research creator not inactive")
    mode=research_state()
    initial_daemon=daemon()
    initial_commerce=commerce(admitted_release=admitted)
    with ExitStack() as locks:
        first=second=None
        if mode=="reconcile":
            for scope in ("guarded-rehearsal","live-pilot"):
                locks.enter_context(existing_lock(BASE/scope))
            no_pilot()
            now=int(time.time())
            first=guarded(BASE/"guarded-rehearsal",now)
            second=staged(BASE/"live-pilot",now)
            historical=historical_stop()
        else:
            historical=historical_tables()
            require(research_state()=="first-install","Research state changed during preflight")
        no_pilot()
        require(daemon()==initial_daemon and commerce(admitted_release=admitted)==initial_commerce,"Commercial runtime changed")
        require(absent(BASE/"live-egress"),"Live egress state changed")
        return {"state":"PRODUCTION_BOOT_MIGRATION_PREFLIGHT_PASS","mode":mode,
                "guarded":first,"staged":second,"historical_tables":historical,
                "prior_recovery":prior,"boot_units":units,
                "docker":initial_daemon,"commerce":initial_commerce,
                "identity_verified":False,"installation_authorized":False,"late_create_excluded":False}


if __name__=="__main__":
    print(json.dumps(inspect_production(),sort_keys=True))
