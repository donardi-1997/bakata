"""Create-only synthetic provisioning primitives for the live catalog candidate.

Both networks are internal; this deliberately cannot pass the live launcher
preflight. No start, provider credentials, network access or image pulls.
Use only on a disposable reviewed Docker host. No general-purpose CLI.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .research_live_launcher import RuntimeBinding, _command, _private_path
from .research_live_recovery import persist_binding, _directory, _sync_directory
from .research_live_supervisor import DockerRuntime
from .research_live_resources import COMPACT_LAB, memory_args

ID = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
DB_TMPFS = "/var/lib/mysql:rw,nosuid,nodev,size=256m,mode=0750"
DB_OPTIONS = ("--innodb-buffer-pool-size=64M","--max-connections=12",
              "--performance-schema=OFF","--tmp-table-size=8M","--max-heap-table-size=8M")


def verify_compact_network(obj):
    if (obj.get("Internal") is not True or obj.get("Driver")!="bridge"
            or obj.get("EnableIPv6") is not False
            or (obj.get("Options") or {}).get("com.docker.network.bridge.gateway_mode_ipv4")!="isolated"):
        raise ValueError("Compact synthetic network not isolated")


def verify_compact_container(obj,role):
    if role not in ("database","proxy"):
        raise ValueError("Unknown compact staged role")
    host=obj["HostConfig"]
    limit=getattr(COMPACT_LAB,role)*1024*1024
    if (host.get("Memory")!=limit or host.get("MemorySwap")!=limit
            or host.get("Privileged") is not False or host.get("IpcMode")!="private"
            or host.get("Dns")!=["127.0.0.1"]):
        raise ValueError("Compact staged resource contract mismatch")
    if role=="database" and ((host.get("Tmpfs") or {})!={"/var/lib/mysql":DB_TMPFS.split(":",1)[1]}
            or obj["Config"].get("Cmd")!=list(DB_OPTIONS)):
        raise ValueError("Compact staged database configuration mismatch")


@dataclass(frozen=True)
class StagedPlan:
    run: str
    until: int
    worker_image: str
    database_image: str
    proxy_image: str
    root: Path
    client_pki: Path

    def __post_init__(self):
        if (not re.fullmatch(r"pilot-ci-stage-[a-f0-9]{16}",self.run)
                or type(self.until) is not int
                or not all(isinstance(v,str) and IMAGE.fullmatch(v) for v in
                    (self.worker_image,self.database_image,self.proxy_image))
                or len({self.worker_image,self.database_image,self.proxy_image})!=3):
            raise ValueError("Exact synthetic staged plan required")
        if (not isinstance(self.root,Path) or not self.root.is_absolute()
                or self.root.name!=self.run or not isinstance(self.client_pki,Path)
                or self.client_pki.parent.parent!=self.root or self.client_pki.name!="client"
                or not re.fullmatch(r"pki-[A-Za-z0-9_-]+",self.client_pki.parent.name)
                or not re.fullmatch(r"/[A-Za-z0-9_./-]+",str(self.client_pki))):
            raise ValueError("Private run paths required")

    def labels(self,role):
        return {"bakata.pilot.run":self.run,"bakata.pilot.role":role,
                "bakata.pilot.until":str(self.until),"bakata.pilot.mode":"synthetic-staged"}

    def label_args(self,role):
        args=[]
        for k,v in self.labels(role).items():
            args+=["--label",k+"="+v]
        return args


def network_args(plan,role):
    if role not in ("private","egress"):
        raise ValueError("Unknown network")
    # Even the candidate egress network is closed for this rehearsal.
    return ["network","create","--driver","bridge","--internal","--ipv6=false",
            "--opt","com.docker.network.bridge.gateway_mode_ipv4=isolated",
            *plan.label_args(role),plan.run+"-"+role]


def _mount(src,dst):
    return ["--mount",f"type=bind,src={src},dst={dst},readonly"]


def container_args(plan,role,private):
    if not ID.fullmatch(private):
        raise ValueError("Exact private network ID required")
    common=["create","--pull=never","--name",plan.run+"-"+role,
            "--network",private,"--restart=no","--log-driver","none","--ipc","private","--dns","127.0.0.1",
            "--security-opt","no-new-privileges",*plan.label_args(role)]
    if role=="database":
        return common+[*memory_args(COMPACT_LAB,"database"),"--cpus",".5","--pids-limit","128",
            "--tmpfs",DB_TMPFS,
            "-e","MARIADB_DATABASE=research","-e","MARIADB_USER=research",
            "-e","MARIADB_PASSWORD_FILE=/run/bakata-private/db-password",
            "-e","MARIADB_RANDOM_ROOT_PASSWORD=1",
            *_mount(plan.root/"db-password","/run/bakata-private/db-password"),
            plan.database_image,*DB_OPTIONS]
    if role=="proxy":
        # No live flag, no upstream address, no executable override.
        return common+["--network-alias","proxy.research.invalid",
            "--read-only","--user","65534:65534","--group-add","33","--cap-drop","ALL",
            *memory_args(COMPACT_LAB,"proxy"),"--cpus",".25","--pids-limit","32",
            *_mount(plan.root/"ledger.sqlite","/run/bakata-pilot/ledger.sqlite"),
            *_mount(plan.client_pki.parent/"server","/run/bakata-proxy-server"),
            plan.proxy_image]
    raise ValueError("Unknown container")


def _intent(state,plan):
    """Persist the scope before creating resources; never replace it."""
    path=state/"staged-intent.json"
    record={"schema":"bakata-synthetic-staged-v2","run":plan.run,"until":plan.until,
            "worker_image":plan.worker_image,"database_image":plan.database_image,
            "proxy_image":plan.proxy_image,"root":str(plan.root),"client_pki":str(plan.client_pki)}
    raw=json.dumps(record,sort_keys=True,separators=(",",":")).encode()
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    _sync_directory(state)
    return hashlib.sha256(raw).hexdigest()


class StageDocker:
    def __init__(self,plan,command=_command):
        if type(plan) is not StagedPlan:
            raise ValueError("Exact staged plan required")
        self.plan,self.command=plan,command
        self.created=[]

    def call(self,args,timeout=15):
        result=self.command(args,timeout=timeout)
        if result.returncode or len(result.stdout)>1024*1024:
            raise RuntimeError("Staged Docker operation failed or uncertain")
        return result.stdout.decode().strip()

    def inspect(self,kind,ident):
        if not ID.fullmatch(ident):
            raise ValueError("Full staged ID required")
        data=json.loads(self.call([kind,"inspect",ident]))
        if not isinstance(data,list) or len(data)!=1 or data[0]["Id"]!=ident:
            raise ValueError("Unexpected staged identity")
        return data[0]

    def verify(self,kind,ident,role):
        obj=self.inspect(kind,ident)
        labels=(obj["Labels"] if kind=="network" else obj["Config"]["Labels"]) or {}
        if any(labels.get(k)!=v for k,v in self.plan.labels(role).items()):
            raise ValueError("Staged labels mismatch")
        if kind=="network":
            if (obj["Internal"] is not True or obj["Driver"]!="bridge"
                    or obj["Name"]!=self.plan.run+"-"+role):
                raise ValueError("Staged network must be internal")
        else:
            expected=getattr(self.plan,role+"_image")
            if (obj["Image"]!=expected or obj["State"]["Status"]!="created"
                    or obj["State"]["Running"] is not False
                    or obj["HostConfig"]["PortBindings"] or obj["HostConfig"]["PublishAllPorts"]
                    or obj["HostConfig"]["RestartPolicy"]["Name"] not in ("","no")
                    or obj["HostConfig"]["LogConfig"]["Type"]!="none"):
                raise ValueError("Staged container mismatch")
            if any(m.get("Type")=="volume" for m in obj["Mounts"]):
                raise ValueError("Persistent volume prohibited")
            if role=="database" and "/var/lib/mysql" not in (obj["HostConfig"]["Tmpfs"] or {}):
                raise ValueError("Disposable DB tmpfs required")
            if role=="proxy" and (obj["HostConfig"]["ReadonlyRootfs"] is not True
                    or "ALL" not in (obj["HostConfig"]["CapDrop"] or [])
                    or obj["HostConfig"].get("GroupAdd")!=["33"]
                    or obj["Config"].get("User")!="65534:65534"
                    or any(v.startswith("BAKATA_RESEARCH_LIVE_PROXY=") for v in obj["Config"]["Env"] or [])):
                raise ValueError("Proxy must remain disabled")
        return obj

    def create(self,kind,role,args):
        ident=self.call(args)
        if not ID.fullmatch(ident):
            raise ValueError("Creation outcome uncertain")
        self.created.append((kind,ident,role))
        obj=self.verify(kind,ident,role)
        if kind=="network":verify_compact_network(obj)
        else:verify_compact_container(obj,role)
        return ident

    def remove_network(self,ident,role):
        if not ID.fullmatch(ident):
            raise ValueError("Full network ID required")
        found=self.call(["network","ls","--no-trunc","--quiet","--filter","id="+ident])
        if not found:
            return
        if found!=ident:
            raise ValueError("Ambiguous network identity")
        self.verify("network",ident,role)
        obj=self.inspect("network",ident)
        if obj["Containers"]:
            raise ValueError("Network still attached")
        self.call(["network","rm",ident])
        remaining=self.call(["network","ls","--no-trunc","--quiet","--filter","id="+ident])
        if remaining:
            raise RuntimeError("Network absence unconfirmed")

    def rollback_created(self):
        # Used only before manifest publication. Never delete by name or
        # guess an ID after an uncertain create. Unknown residue blocks GO.
        failures=[]
        for kind,ident,role in reversed(self.created):
            try:
                if kind=="network":
                    self.remove_network(ident,role)
                else:
                    self.verify(kind,ident,role)
                    if self.call(["container","rm",ident])!=ident:
                        raise RuntimeError("Container removal unconfirmed")
                    if self.call(["container","ls","--all","--quiet","--no-trunc","--filter","id="+ident]):
                        raise RuntimeError("Container remains")
            except Exception:
                failures.append(role)
        if failures:
            raise RuntimeError("Staged rollback unconfirmed: "+",".join(failures))


def stage(state,plan,docker):
    """Create stopped resources, then publish immutable binding.

    Caller holds the exclusive lifecycle lock and prepared PKI/ledger.
    This path is synthetic only. Its review hash describes the staging
    intent, not a network audit or permission to run the live launcher.
    """
    if os.geteuid()!=0 or type(plan) is not StagedPlan or docker.plan!=plan:
        raise ValueError("Trusted synthetic stage required")
    if not time.time()<plan.until<=time.time()+1800:
        raise ValueError("Stage deadline invalid")
    _directory(state,0,0,0o700)
    _directory(state/"runs",0,0,0o700)
    _directory(plan.root,0,0,0o700)
    if plan.root!=state/"runs"/plan.run or (state/"current.json").exists() or (state/"current.json").is_symlink():
        raise ValueError("Existing or foreign runtime")
    _private_path(plan.root/"ledger.sqlite",directory=False,uid=0,gid=33,mode=0o640)
    _private_path(plan.root/"db-password",directory=False,uid=33,gid=33,mode=0o400)
    _private_path(plan.client_pki.parent,directory=True,uid=0,gid=0,mode=0o700)
    _private_path(plan.client_pki,directory=True,uid=0,gid=33,mode=0o750)
    _private_path(plan.client_pki.parent/"server",directory=True,uid=0,gid=65534,mode=0o750)
    review=_intent(state,plan)
    try:
        private=docker.create("network","private",network_args(plan,"private"))
        egress=docker.create("network","egress",network_args(plan,"egress"))
        database=docker.create("container","database",container_args(plan,"database",private))
        proxy=docker.create("container","proxy",container_args(plan,"proxy",private))
        docker.call(["network","connect",egress,proxy])
        for role,ident,expected in (("database",database,{private}),("proxy",proxy,{private,egress})):
            obj=docker.verify("container",ident,role)
            # A stopped container may not yet have endpoint/NetworkID values.
            # Resolve the configured keys to exact inspected network names/IDs,
            # and reject any conflicting nonempty NetworkID.
            networks={n:docker.verify("network",n,r)["Name"]
                      for n,r in ((private,"private"),(egress,"egress")) if n in expected}
            configured=obj["NetworkSettings"]["Networks"]
            resolved=set()
            for key,value in configured.items():
                matches={n for n,name in networks.items() if key in (n,name)}
                if len(matches)!=1 or value.get("NetworkID") not in ("",None,*matches):
                    raise ValueError("Staged network configuration mismatch")
                resolved.update(matches)
            if resolved!=expected or len(configured)!=len(expected):
                raise ValueError("Staged topology mismatch")
        binding=RuntimeBinding(plan.run,plan.until,plan.worker_image,database,plan.database_image,
            proxy,plan.proxy_image,private,egress,plan.root,plan.client_pki,review)
        persist_binding(state,binding)
        return binding
    except Exception:
        # Manifest may be partially written. Never replace or remove it.
        docker.rollback_created()
        raise


def teardown(binding,docker):
    """Cleanup exact stopped containers and networks; keep durable records."""
    runtime=DockerRuntime(binding,docker.command)
    failures=[]
    for role,action in (("proxy",lambda:runtime.remove_fixed("proxy")),
                        ("workers",runtime.remove_workers),
                        ("database",lambda:runtime.remove_fixed("database")),
                        ("inventory",runtime.confirm_absent)):
        try:
            action()
        except Exception:
            failures.append(role)
    if failures:
        raise RuntimeError("Staged container cleanup unconfirmed: "+",".join(failures))
    for role,ident in (("egress",binding.egress_network),("private",binding.private_network)):
        try:
            docker.remove_network(ident,role)
        except Exception:
            failures.append(role)
    if failures:
        raise RuntimeError("Staged network cleanup unconfirmed: "+",".join(failures))
    return {"containers":"absent","networks":"absent","provider_calls":0}
