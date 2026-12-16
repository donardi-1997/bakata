"""Live-shaped, deny-only Docker provisioner. No provider call or live startup.

Uses immutable local candidate images, exact static addresses and isolated
DB/worker network. The proxy is created but deliberately disabled. Persist
all ownership before Docker creation. A failed or ambiguous creation leaves
the intent and deny rules intact for recovery, not automatic retry.
"""
from dataclasses import dataclass, asdict
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import time

from .research_live_egress import EgressBinding
from .research_live_dns import DnsBoundary
from .research_live_host_firewall import DenyAdapter
from .research_live_launcher import RuntimeBinding, _command, _private_path
from .research_live_recovery import _directory, _sync_directory, persist_binding
from .research_live_resources import COMPACT_LAB, COMPACT_PROFILES, require_capacity, validate_profile
from .research_live_staging import ID, IMAGE, container_args, verify_compact_container


@dataclass(frozen=True)
class ShapePlan:
    boundary:EgressBinding
    private_subnet:str
    proxy_private:str
    database_private:str
    until:int
    worker_image:str
    database_image:str
    proxy_image:str
    root:Path
    client_pki:Path
    guarded_proxy:bool=False

    def __post_init__(self):
        if type(self.boundary) is not EgressBinding or type(self.until) is not int or type(self.guarded_proxy) is not bool:
            raise ValueError("Exact bounded shape required")
        net=ipaddress.IPv4Network(self.private_subnet,strict=True)
        addresses=[ipaddress.IPv4Address(v) for v in (self.proxy_private,self.database_private)]
        if (str(net)!=self.private_subnet or net.prefixlen!=24
                or not net.subnet_of(ipaddress.IPv4Network("10.0.0.0/8"))
                or net.overlaps(ipaddress.IPv4Network(self.boundary.subnet))
                or len(set(addresses))!=2 or any(a not in net or a in
                    (net.network_address,net.network_address+1,net.broadcast_address) for a in addresses)):
            raise ValueError("Dedicated non-overlapping private addresses required")
        DnsBoundary(self.proxy_private,self.boundary.provider)
        images=(self.worker_image,self.database_image,self.proxy_image)
        if any(not isinstance(v,str) or not IMAGE.fullmatch(v) for v in images) or len(set(images))!=3:
            raise ValueError("Distinct immutable images required")
        if (not isinstance(self.root,Path) or not self.root.is_absolute() or self.root.name!=self.run
                or not isinstance(self.client_pki,Path) or self.client_pki.parent.parent!=self.root
                or self.client_pki.name!="client" or not self.client_pki.parent.name.startswith("pki-")):
            raise ValueError("Exact private run paths required")

    @property
    def run(self):return self.boundary.run

    def labels(self,role):
        return {"bakata.pilot.run":self.run,"bakata.pilot.role":role,
                "bakata.pilot.until":str(self.until),"bakata.pilot.mode":"live-shape-guarded-denied" if self.guarded_proxy else "live-shape-denied"}

    def label_args(self,role):
        return [v for k,value in self.labels(role).items() for v in ("--label",k+"="+value)]


def network_args(plan,role):
    common=["network","create","--driver","bridge","--ipv6=false",*plan.label_args(role)]
    if role=="private":
        return common+["--internal","--subnet",plan.private_subnet,
                       "--opt","com.docker.network.bridge.gateway_mode_ipv4=isolated",plan.run+"-private"]
    if role=="egress":
        return common+["--subnet",plan.boundary.subnet,
                       "--opt","com.docker.network.bridge.name="+plan.boundary.bridge,plan.run+"-egress"]
    raise ValueError("Unknown shape network")


def proxy_env(plan):
    return {"BAKATA_RESEARCH_LIVE_PROXY":"1","BAKATA_PILOT_RUN":plan.run,
            "BAKATA_PILOT_UNTIL":str(plan.until),"BAKATA_LIVE_PROXY_BIND":plan.proxy_private,
            "BAKATA_LIVE_PROVIDER_IPV4":plan.boundary.provider}


def fixed_args(plan,role,private):
    args=container_args(plan,role,private)
    insert=args.index("--network")+2
    dns=DnsBoundary(plan.proxy_private,plan.boundary.provider)
    extra=["--ip",plan.database_private if role=="database" else plan.proxy_private]
    extra+=list(dns.host_args()) if role=="database" else ["--add-host","api.dropi.co:"+dns.provider]
    if role=="proxy" and plan.guarded_proxy:
        extra += ["--mount",f"type=bind,src={plan.root/'proxy-gate'},dst=/run/bakata-proxy-gate,readonly"]
        for key,value in proxy_env(plan).items():
            extra += ["-e",key+"="+value]
    return args[:insert]+extra+args[insert:]


class ShapeDocker:
    def __init__(self,plan,command=_command):
        if type(plan) is not ShapePlan:raise ValueError("Exact shape plan required")
        self.plan,self.command=plan,command

    def call(self,args,timeout=15):
        p=self.command(args,timeout=timeout)
        if p.returncode or len(p.stdout)>1024*1024:
            raise RuntimeError("Docker shape operation failed or uncertain")
        return p.stdout.decode().strip()

    def inventory(self,kind):
        args=[kind,"ls","--quiet","--no-trunc"]
        if kind=="container":args+=["--all"]
        args+=["--filter","label=bakata.pilot.run="+self.plan.run]
        ids=self.call(args).splitlines()
        if len(set(ids))!=len(ids) or any(not ID.fullmatch(i) for i in ids):
            raise ValueError("Ambiguous shape inventory")
        return set(ids)

    def inspect(self,kind,ident):
        if not ID.fullmatch(ident):raise ValueError("Exact Docker ID required")
        data=json.loads(self.call([kind,"inspect",ident]))
        if len(data)!=1 or data[0]["Id"]!=ident:raise ValueError("Shape identity mismatch")
        return data[0]

    def verify(self,kind,ident,role,*,running=False):
        p=self.plan
        obj=self.inspect(kind,ident)
        labels=(obj["Labels"] if kind=="network" else obj["Config"]["Labels"]) or {}
        if any(labels.get(k)!=v for k,v in p.labels(role).items()):
            raise ValueError("Unexpected shape labels")
        if kind=="network":
            if role not in ("private","egress"):raise ValueError("Unexpected network role")
            private=role=="private"
            configs=obj["IPAM"].get("Config") or []
            options=obj.get("Options") or {}
            if (obj["Name"]!=p.run+"-"+role or obj["Driver"]!="bridge"
                    or obj["Internal"] is not private or obj["EnableIPv6"] is not False
                    or len(configs)!=1 or configs[0]["Subnet"]!=(p.private_subnet if private else p.boundary.subnet)
                    or (private and options.get("com.docker.network.bridge.gateway_mode_ipv4")!="isolated")
                    or (not private and options.get("com.docker.network.bridge.name")!=p.boundary.bridge)):
                raise ValueError("Unexpected network shape")
        else:
            if role not in ("database","proxy"):raise ValueError("Unexpected fixed role")
            host,cfg=obj["HostConfig"],obj["Config"]
            verify_compact_container(obj,role)
            expected_mounts=({"/run/bakata-private/db-password":str(p.root/"db-password")} if role=="database" else
                {"/run/bakata-pilot/ledger.sqlite":str(p.root/"ledger.sqlite"),
                 "/run/bakata-proxy-server":str(p.client_pki.parent/"server")})
            if role=="proxy" and p.guarded_proxy:
                expected_mounts["/run/bakata-proxy-gate"]=str(p.root/"proxy-gate")
            mounts=[m for m in obj["Mounts"] if m.get("Type")!="tmpfs"]
            dns=DnsBoundary(p.proxy_private,p.boundary.provider)
            hosts=list(dns.host_args()[1::2]) if role=="database" else ["api.dropi.co:"+dns.provider]
            if (obj["Name"]!="/"+p.run+"-"+role or obj["Image"]!=getattr(p,role+"_image")
                    or obj["State"]["Status"]!=("running" if running else "created") or obj["State"]["Running"] is not running
                    or host["PortBindings"] or host["PublishAllPorts"]
                    or host["RestartPolicy"]["Name"] not in ("","no")
                    or host["LogConfig"]["Type"]!="none" or host.get("ExtraHosts")!=hosts
                    or len(mounts)!=len(expected_mounts)
                    or any(m.get("Type")!="bind" or m.get("RW") is not False
                           or expected_mounts.get(m.get("Destination"))!=m.get("Source") for m in mounts)
                    or {m["Destination"] for m in mounts}!=set(expected_mounts)):
                raise ValueError("Unexpected stopped runtime shape")
            if role=="proxy" and (host["ReadonlyRootfs"] is not True or host["CapAdd"]
                    or "ALL" not in (host["CapDrop"] or []) or cfg["User"]!="65534:65534"
                    or host.get("GroupAdd")!=["33"]
                    or cfg.get("Entrypoint")!=["python","-m","intelligence.research_live_proxy"]
                    or cfg.get("Cmd") not in (None,[])
                    or any(e.startswith(("BAKATA_RESEARCH_PROXY_FIXTURE=","BAKATA_RESEARCH_FIXTURE=")) for e in cfg["Env"] or [])):
                raise ValueError("Unexpected proxy execution contract")
            if role=="proxy":
                expected=proxy_env(p) if p.guarded_proxy else {}
                actual=[e for e in cfg["Env"] or [] if e.split("=",1)[0] in proxy_env(p)]
                if sorted(actual)!=sorted(k+"="+v for k,v in expected.items()):
                    raise ValueError("Unexpected proxy startup environment")
            if running and role!="proxy":
                raise ValueError("Running verification reserved for proxy")
            if running and not p.guarded_proxy:
                raise ValueError("Proxy activation prohibited in shape rehearsal")
        return obj

    def create(self,kind,role,args):
        ident=self.call(args)
        self.verify(kind,ident,role)
        return ident

    def topology(self,private,external,database,proxy):
        names={private:self.plan.run+"-private",external:self.plan.run+"-egress"}
        for role,ident,expected in (("database",database,{private}),("proxy",proxy,{private,external})):
            obj=self.verify("container",ident,role)
            actual=set()
            for key,value in obj["NetworkSettings"]["Networks"].items():
                matched={n for n in expected if key in (n,names[n])}
                if len(matched)!=1 or value.get("NetworkID") not in (None,"",*matched):
                    raise ValueError("Unexpected stopped network membership")
                netid=next(iter(matched))
                ip=(self.plan.database_private if role=="database" else
                    self.plan.proxy_private if netid==private else self.plan.boundary.proxy)
                if (value.get("IPAMConfig") or {}).get("IPv4Address")!=ip:
                    raise ValueError("Static address not reserved")
                actual.add(netid)
            if actual!=expected or len(obj["NetworkSettings"]["Networks"])!=len(expected):
                raise ValueError("Shape topology mismatch")

    def cleanup_stopped(self):
        """Only exact stopped resources. Keep durable evidence and firewall."""
        owned={}
        for kind,roles in (("container",("proxy","database")),("network",("egress","private"))):
            for ident in self.inventory(kind):
                obj=self.inspect(kind,ident)
                labels=obj["Labels"] if kind=="network" else obj["Config"]["Labels"]
                role=labels.get("bakata.pilot.role")
                if role not in roles or role in owned:raise ValueError("Ambiguous cleanup scope")
                self.verify(kind,ident,role)
                owned[role]=ident
        for kind,roles in (("container",("proxy","database")),("network",("egress","private"))):
            for role in roles:
                if role not in owned:continue
                ident=owned[role]
                obj=self.verify(kind,ident,role)
                if kind=="network" and obj["Containers"]:raise ValueError("Network still attached")
                args=[kind,"rm"]
                if kind=="container":args+=["-v"]
                if self.call(args+[ident])!=ident:raise RuntimeError("Scoped removal uncertain")
        if self.inventory("container") or self.inventory("network"):
            raise RuntimeError("Shape resources remain")


def stage_shape(state,plan,docker,deny,*,verify_host,deny_prepared=False,profile=COMPACT_LAB):
    """One create-only run; caller holds lifecycle lock. No starts or grants."""
    if os.geteuid()!=0 or type(plan) is not ShapePlan or docker.plan!=plan or deny.binding!=plan.boundary:
        raise ValueError("Exact trusted shape required")
    if not time.time()<plan.until<=time.time()+300:
        raise ValueError("Shape deadline invalid")
    for path in (state,state/"runs",plan.root):_directory(path,0,0,0o700)
    if plan.root!=state/"runs"/plan.run or docker.inventory("container") or docker.inventory("network"):
        raise ValueError("Existing or foreign shape")
    if (state/"current.json").exists() or (state/"current.json").is_symlink():
        raise ValueError("Existing runtime binding")
    _private_path(plan.root/"ledger.sqlite",directory=False,uid=0,gid=33,mode=0o640)
    _private_path(plan.root/"db-password",directory=False,uid=33,gid=33,mode=0o400)
    _private_path(plan.client_pki,directory=True,uid=0,gid=33,mode=0o750)
    _private_path(plan.client_pki.parent/"server",directory=True,uid=0,gid=65534,mode=0o750)
    if plan.guarded_proxy:
        gate=plan.root/"proxy-gate"
        _private_path(gate,directory=True,uid=0,gid=0,mode=0o755)
        if list(gate.iterdir()):raise ValueError("Gate must be empty before provisioning")
    validate_profile(profile)
    if profile not in COMPACT_PROFILES:
        raise ValueError("Compact shape resource profile required")
    require_capacity(profile)
    if verify_host() is not True:raise ValueError("Host isolation preflight required")
    record=asdict(plan);record["root"]=str(plan.root);record["client_pki"]=str(plan.client_pki)
    raw=json.dumps({"schema":"bakata-live-shape-denied-v1","plan":record},sort_keys=True,separators=(",",":")).encode()
    fd=os.open(state/"shape-intent.json",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:f.write(raw);f.flush();os.fsync(f.fileno())
    _sync_directory(state)
    if deny_prepared is True:
        # Composed lifecycle already installed exact denies and empty lease.
        deny.verify()
        deny._bridge_absent()
    elif deny_prepared is False:
        deny.install()
    else:
        raise ValueError("Explicit deny preparation mode required")
    private=docker.create("network","private",network_args(plan,"private"))
    external=docker.create("network","egress",network_args(plan,"egress"))
    database=docker.create("container","database",fixed_args(plan,"database",private))
    proxy=docker.create("container","proxy",fixed_args(plan,"proxy",private))
    docker.call(["network","connect","--ip",plan.boundary.proxy,external,proxy])
    docker.topology(private,external,database,proxy)
    deny.verify()
    binding=RuntimeBinding(plan.run,plan.until,plan.worker_image,database,plan.database_image,
        proxy,plan.proxy_image,private,external,plan.root,plan.client_pki,hashlib.sha256(raw).hexdigest())
    persist_binding(state,binding)
    return binding
