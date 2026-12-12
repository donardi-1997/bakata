"""Candidate local Docker launcher for the bounded pilot.

Requires an independently audited deployment and a trusted root controller.
Does not provision networks, fetch secrets, start DB/proxy or enable the pilot.
The reviewed deployment must enforce host egress and an independent watchdog.
"""
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import time

from .research_live_pilot import PilotLedger
from .dropify_bridge import MAX_CATALOG_PAGE
from .dropify_capture import MAX_PAGES_PER_RUN
from .research_live_resources import STANDARD, COMPACT_PROFILES, memory_args, validate_profile, require_capacity

DOCKER=("/usr/bin/docker","--host","unix:///var/run/docker.sock")
ENV={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/root","DOCKER_CONFIG":"/root/.docker"}
MAX_OUTPUT=262144
WORKER_TMPFS={"/tmp":"rw,nosuid,nodev,noexec,size=64m,mode=1777",
              "/var/www/html":"rw,nosuid,nodev,noexec,size=16m,mode=0755"}


@dataclass(frozen=True)
class RuntimeBinding:
    run:str
    until:int
    worker_image:str
    database:str
    database_image:str
    proxy:str
    proxy_image:str
    private_network:str
    egress_network:str
    root:Path
    client_pki:Path
    network_review_sha256:str

    def __post_init__(self):
        if (not re.fullmatch(r"pilot-[A-Za-z0-9_-]{1,58}",self.run)
            or type(self.until) is not int
            or not all(re.fullmatch(r"[0-9a-f]{64}",v) for v in
                       (self.database,self.proxy,self.private_network,self.egress_network,self.network_review_sha256))
            or self.database==self.proxy or self.private_network==self.egress_network
            or not all(re.fullmatch(r"sha256:[0-9a-f]{64}",v) for v in
                       (self.worker_image,self.database_image,self.proxy_image))
            or len({self.worker_image,self.database_image,self.proxy_image})!=3):
            raise ValueError("Exact reviewed runtime binding required")
        for path in (self.root,self.client_pki):
            if not isinstance(path,Path) or not path.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9_./-]+",str(path)):
                raise ValueError("Private fixed mount path required")
        if self.root not in self.client_pki.parents:
            raise ValueError("Pilot PKI must remain in its private runtime root")


def create_arguments(binding,scope,last,*,profile=STANDARD,first=1):
    validate_profile(profile)
    if (scope["run"]!=binding.run or scope["until"]!=binding.until
        or not re.fullmatch(r"[1-9][0-9]{0,9}",scope["store"])
        or not re.fullmatch(r"[0-9a-f]{32}",scope["attempt"])
        or type(scope["page"]) is not int or type(last) is not int
        or type(first) is not int or not 1<=first<=scope["page"]<=last<=MAX_CATALOG_PAGE
        or last-first>=MAX_PAGES_PER_RUN):
        raise ValueError("Reserved page scope mismatch")
    args=["create","--pull=never","--name","bk-pilot-page-"+scope["attempt"],"--interactive",
          "--network","container:"+binding.database,"--restart=no","--read-only",
          "--ipc","private","--tmpfs","/tmp:"+WORKER_TMPFS["/tmp"],
          "--tmpfs","/var/www/html:"+WORKER_TMPFS["/var/www/html"],"--user","33:33",
          "--cap-drop","ALL","--security-opt","no-new-privileges","--pids-limit","64",
          *memory_args(profile,"worker"),"--cpus",".75","--log-driver","none","--stop-timeout","2",
          "--label","bakata.pilot.role=worker","--label","bakata.pilot.run="+binding.run,
          "--label","bakata.pilot.until="+str(binding.until),
          "--label","bakata.pilot.attempt="+scope["attempt"]]
    for src,dst in ((binding.root/"ledger.sqlite","/run/bakata-pilot/ledger.sqlite"),
                    (binding.root/"db-password","/run/bakata-private/db-password"),
                    (binding.client_pki,"/run/bakata-proxy-client")):
        args+=["--mount",f"type=bind,src={src},dst={dst},readonly"]
    for key,value in (("BAKATA_RESEARCH_LIVE_PILOT","1"),("BAKATA_PILOT_RUN",binding.run),
                      ("BAKATA_PILOT_STORE",scope["store"]),("BAKATA_PILOT_LAST",str(last)),
                      ("BAKATA_PILOT_UNTIL",str(binding.until)),
                      ("BAKATA_PILOT_FIRST",str(first))):
        args+=["-e",key+"="+value]
    return args+[binding.worker_image,"page",scope["run"],scope["store"],str(scope["page"]),scope["attempt"]]


def _command(args,timeout=5):
    return subprocess.run([*DOCKER,*args],env=ENV,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)


def _inspect(kind,ident):
    p=_command([kind,"inspect",ident])
    if p.returncode or len(p.stdout)>1024*1024:
        raise ValueError("Runtime identity unverified")
    data=json.loads(p.stdout)
    if not isinstance(data,list) or len(data)!=1 or data[0]["Id"]!=ident:
        raise ValueError("Runtime identity mismatch")
    return data[0]


def _private_path(path,*,directory,uid,gid,mode):
    s=path.lstat()
    if path.resolve()!=path or s.st_uid!=uid or s.st_gid!=gid or stat.S_IMODE(s.st_mode)!=mode:
        raise ValueError("Private mount metadata mismatch")
    if not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink==1):
        raise ValueError("Private mount type mismatch")


def verify_runtime_limits(obj,role,profile):
    """Do not discount running roles from host admission without their hard caps."""
    validate_profile(profile)
    if role not in ("database","proxy"):
        raise ValueError("Unexpected fixed runtime role")
    host=obj["HostConfig"]
    limit=getattr(profile,role)*1024*1024
    if (host.get("Memory")!=limit or host.get("MemorySwap")!=limit
            or host.get("IpcMode")!="private" or host.get("Dns")!=["127.0.0.1"]):
        raise ValueError("Fixed runtime resource mismatch")
    if profile in COMPACT_PROFILES and role=="database":
        # Import locally to avoid the staging/launcher dependency cycle.
        from .research_live_staging import DB_TMPFS, DB_OPTIONS
        if ((host.get("Tmpfs") or {})!={"/var/lib/mysql":DB_TMPFS.split(":",1)[1]}
                or obj["Config"].get("Cmd")!=list(DB_OPTIONS)):
            raise ValueError("Compact database configuration mismatch")


def preflight(binding,*,profile=STANDARD):
    validate_profile(profile)
    if os.geteuid()!=0 or time.time()>=binding.until:
        raise ValueError("Trusted current controller required")
    _private_path(binding.root,directory=True,uid=0,gid=0,mode=0o700)
    _private_path(binding.root/"ledger.sqlite",directory=False,uid=0,gid=33,mode=0o640)
    _private_path(binding.root/"db-password",directory=False,uid=33,gid=33,mode=0o400)
    _private_path(binding.client_pki,directory=True,uid=0,gid=33,mode=0o750)
    for file in ("ca.pem","client.pem","client.key"):
        _private_path(binding.client_pki/file,directory=False,uid=0,gid=33,mode=0o440)
    net=_inspect("network",binding.private_network)
    egress=_inspect("network",binding.egress_network)
    if (net["Internal"] is not True or net["Driver"]!="bridge" or egress["Internal"] is not False
        or egress["Driver"]!="bridge" or set(net["Containers"] or {})!={binding.database,binding.proxy}
        or set(egress["Containers"] or {})!={binding.proxy}):
        raise ValueError("Unexpected network members")
    if profile in COMPACT_PROFILES:
        if (net.get("EnableIPv6") is not False or egress.get("EnableIPv6") is not False
                or (net.get("Options") or {}).get("com.docker.network.bridge.gateway_mode_ipv4")!="isolated"):
            raise ValueError("Compact private network not isolated")
    for role,ident,image,net_ids in (
        ("database",binding.database,binding.database_image,{binding.private_network}),
        ("proxy",binding.proxy,binding.proxy_image,{binding.private_network,binding.egress_network})):
        obj=_inspect("container",ident)
        cfg=obj["Config"];host=obj["HostConfig"];labels=cfg["Labels"] or {}
        networks=obj["NetworkSettings"]["Networks"]
        if (obj["Image"]!=image or obj["State"]["Status"]!="running"
            or labels.get("bakata.pilot.role")!=role or labels.get("bakata.pilot.run")!=binding.run
            or labels.get("bakata.pilot.until")!=str(binding.until)
            or {v["NetworkID"] for v in networks.values()}!=net_ids
            or host["Privileged"] or host["PortBindings"] or host["PublishAllPorts"]
            or host["RestartPolicy"]["Name"] not in ("","no")
            or any(m.get("Destination") in ("/var/run/docker.sock","/run/docker.sock") for m in obj["Mounts"])):
            raise ValueError("Unexpected live runtime")
        verify_runtime_limits(obj,role,profile)
        if role=="proxy":
            if (host["ReadonlyRootfs"] is not True or host["CapAdd"]
                or "ALL" not in (host["CapDrop"] or []) or cfg["User"]!="65534:65534"
                or not any("proxy.research.invalid" in (v.get("Aliases") or []) and v["NetworkID"]==binding.private_network for v in networks.values())):
                raise ValueError("Proxy not isolated")
    # This is topology verification, NOT verification of host firewall,
    # DNS, metadata denial or the review hash. Those must be verified before
    # invoking this internal API; no CLI is supplied to self-authorize.


def _attach(ident,frame,deadline):
    p=subprocess.Popen([*DOCKER,"start","--attach","--interactive",ident],env=ENV,
                       stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    data=bytearray()
    try:
        p.stdin.write(frame);p.stdin.close()
        with selectors.DefaultSelector() as selector:
            selector.register(p.stdout,selectors.EVENT_READ)
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0 or not selector.select(remaining):
                    raise TimeoutError("Page deadline")
                chunk=os.read(p.stdout.fileno(),16384)
                if not chunk:break
                data.extend(chunk)
                if len(data)>MAX_OUTPUT:
                    raise ValueError("Page output exceeds limit")
        if p.wait(timeout=max(.001,deadline-time.monotonic()))!=0:
            raise ValueError("Page process failed")
        return bytes(data)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=2)
        p.stdout.close()
        if not p.stdin.closed:p.stdin.close()


def _remove(ident):
    p=_command(["container","rm","-f","-v",ident],timeout=8)
    if p.returncode or p.stdout.decode().strip()!=ident:
        raise ValueError("Worker removal unconfirmed")
    q=_command(["container","inspect",ident])
    if q.returncode==0 or b"No such" not in q.stderr:
        raise ValueError("Worker absence unconfirmed")


def verify_created_worker(obj,binding,scope,last,*,profile=STANDARD,first=1):
    """Reject runtime drift before starting a worker or handing it a secret."""
    validate_profile(profile)
    cfg=obj["Config"]
    host=obj["HostConfig"]
    labels=cfg["Labels"] or {}
    expected_labels={
        "bakata.pilot.role":"worker","bakata.pilot.run":binding.run,
        "bakata.pilot.until":str(binding.until),"bakata.pilot.attempt":scope["attempt"],
    }
    expected_env={
        "BAKATA_RESEARCH_LIVE_PILOT":"1","BAKATA_PILOT_RUN":binding.run,
        "BAKATA_PILOT_STORE":scope["store"],"BAKATA_PILOT_LAST":str(last),
        "BAKATA_PILOT_FIRST":str(first),
        "BAKATA_PILOT_UNTIL":str(binding.until),
    }
    env_entries=cfg["Env"] or []
    if any([v for v in env_entries if v.split("=",1)[0]==key]!=[key+"="+value]
           for key,value in expected_env.items()):
        raise ValueError("Worker environment mismatch")
    if any(v.split("=",1)[0] in {"BAKATA_RESEARCH_FIXTURE","BAKATA_DROPIFY_SANDBOX"}
           for v in env_entries):
        raise ValueError("Worker fixture environment present")
    mounts={
        "/run/bakata-pilot/ledger.sqlite":str(binding.root/"ledger.sqlite"),
        "/run/bakata-private/db-password":str(binding.root/"db-password"),
        "/run/bakata-proxy-client":str(binding.client_pki),
    }
    tmpfs=host.get("Tmpfs") or {}
    if tmpfs!=WORKER_TMPFS:
        raise ValueError("Worker tmpfs mismatch")
    all_mounts=obj["Mounts"]
    temporary=[m for m in all_mounts if m.get("Type")=="tmpfs"]
    if (any(m.get("Destination") not in WORKER_TMPFS for m in temporary)
        or len({m.get("Destination") for m in temporary})!=len(temporary)):
        raise ValueError("Worker temporary mounts mismatch")
    actual=[m for m in all_mounts if m.get("Type")!="tmpfs"]
    if (len(actual)!=len(mounts) or
        any(m.get("Type")!="bind" or m.get("RW") is not False
            or mounts.get(m.get("Destination"))!=m.get("Source") for m in actual)
        or {m["Destination"] for m in actual}!=set(mounts)):
        raise ValueError("Worker mounts mismatch")
    if (obj["Image"]!=binding.worker_image or obj["State"]["Status"]!="created"
        or any(labels.get(k)!=v for k,v in expected_labels.items())
        or cfg["User"]!="33:33" or cfg["Tty"] is not False or cfg["OpenStdin"] is not True
        or cfg["Cmd"]!=["page",scope["run"],scope["store"],str(scope["page"]),scope["attempt"]]
        or cfg["Entrypoint"]!=["/bin/sh","/opt/bakata/run-live.sh"]
        or host["NetworkMode"]!="container:"+binding.database
        or host["ReadonlyRootfs"] is not True or host["Privileged"] is not False
        or host["CapAdd"] or "ALL" not in (host["CapDrop"] or [])
        or not any(v in ("no-new-privileges","no-new-privileges:true")
                   for v in (host["SecurityOpt"] or []))
        or host["PortBindings"] or host["PublishAllPorts"] is not False
        or host["RestartPolicy"]["Name"] not in ("","no")
        or host["LogConfig"]["Type"]!="none" or host["PidsLimit"]!=64
        or host["Memory"]!=profile.worker*1024*1024
        or host.get("MemorySwap")!=profile.worker*1024*1024 or host["NanoCpus"]!=750000000
        or host.get("PidMode") not in ("",None) or host.get("IpcMode")!="private"
        or host.get("Devices") or host.get("DeviceRequests")):
        raise ValueError("Worker runtime mismatch")


class DockerPageLauncher:
    """Internal callback after independent network/watchdog approval.

    Caller must serialize access and must not restart the proxy or recreate
    the ledger. Controller death requires the independent supervisor.
    """
    def __init__(self,ledger,binding,*,profile=STANDARD):
        validate_profile(profile)
        if type(ledger) is not PilotLedger or type(binding) is not RuntimeBinding or ledger.path!=binding.root/"ledger.sqlite":
            raise ValueError("Exact pilot ledger binding required")
        self.ledger,self.binding,self.profile=ledger,binding,profile

    def __call__(self,scope,*,stdin,timeout):
        ident=None
        try:
            if (not isinstance(stdin,bytes) or not 0<len(stdin)<=4096
                or type(timeout) not in (float,int) or not math.isfinite(timeout) or not 0<timeout<=35):
                raise ValueError("Bounded page delivery required")
            deadline=time.monotonic()+min(timeout,self.binding.until-time.time())
            with self.ledger._txn():
                s,p=self.ledger._reservation(scope,"reserved")
                if not p["reserved_at"]<=int(time.time())<s["until"] or time.time()-p["reserved_at"]>45:
                    raise ValueError("Expired reservation")
            preflight(self.binding,profile=self.profile)
            require_capacity(self.profile,active=("database","proxy"))
            left=deadline-time.monotonic()
            if left<=0:raise TimeoutError()
            created=_command(create_arguments(self.binding,scope,s["last"],profile=self.profile,first=s.get("first",1)),timeout=min(left,8))
            value=created.stdout.decode().strip()
            if created.returncode or not re.fullmatch(r"[0-9a-f]{64}",value):
                # Creation outcome may be ambiguous. Keep reservation; do not
                # guess a container ID or retry. External supervisor reconciles.
                raise ValueError("Worker creation uncertain")
            obj=_inspect("container",value)
            verify_created_worker(obj,self.binding,scope,s["last"],profile=self.profile,first=s.get("first",1))
            ident=value
            if deadline<=time.monotonic():raise TimeoutError()
            return _attach(ident,stdin,deadline)
        except Exception:
            raise ValueError("Pilot worker blocked or uncertain; do not retry") from None
        finally:
            if ident is not None:
                try:_remove(ident)
                except Exception:raise ValueError("Pilot worker cleanup uncertain; do not retry") from None
