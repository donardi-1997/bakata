"""Deny-only live-shaped database and reader boot. No page capture or proxy start.

Caller holds the lifecycle lock, owns the exact shape, and must reconcile
all resources after any exception. No AWS session or supplier secret.
"""
import ipaddress
import json
import os
import secrets
import shlex
import subprocess
import time

from .research_live_dns import DnsBoundary
from .research_live_shape import ShapeDocker
from .research_live_recovery import load_binding
from .research_live_resources import COMPACT_LAB, require_capacity
from .research_live_staged_boot import worker_args, _check_worker
from .research_live_staging import ID, verify_compact_container
from .research_live_supervisor import DockerRuntime


def verify_private_routes(rows,subnet):
    if (not isinstance(rows,list) or len(rows)!=1
            or rows[0].get("dst")!=subnet or rows[0].get("gateway") is not None
            or rows[0].get("scope")!="link"):
        raise ValueError("Unexpected database route")


class PrivateDnsGuard:
    """Pin the actual namespace FD, not a reusable process ID."""
    def __init__(self,pid,plan):
        if os.geteuid()!=0 or type(pid) is not int or pid<=1:
            raise ValueError("Trusted namespace required")
        self.pid,self.plan=pid,plan
        self.boundary=DnsBoundary(plan.proxy_private,plan.boundary.provider)
        self.fd=os.open(f"/proc/{pid}/ns/net",os.O_RDONLY)
        try:
            self.identity=os.fstat(self.fd)
            host=os.stat("/proc/1/ns/net")
            if (self.identity.st_dev,self.identity.st_ino)==(host.st_dev,host.st_ino):
                raise ValueError("Host namespace prohibited")
            self.check_identity()
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        os.close(self.fd)

    def check_identity(self):
        info=os.stat(f"/proc/{self.pid}/ns/net")
        if (info.st_dev,info.st_ino)!=(self.identity.st_dev,self.identity.st_ino):
            raise ValueError("Database namespace changed")

    def call(self,*args):
        self.check_identity()
        p=subprocess.run(["/usr/bin/nsenter",f"--net=/proc/self/fd/{self.fd}",*args],
                         pass_fds=(self.fd,),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL,timeout=5,check=False,
                         env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
        self.check_identity()
        if p.returncode or len(p.stdout)>1024*1024:
            raise RuntimeError("Namespace inspection or mutation uncertain")
        return p.stdout.decode()

    def routes(self):
        verify_private_routes(json.loads(self.call("/usr/sbin/ip","-j","-4","route","show")),
                              self.plan.private_subnet)
        rows=json.loads(self.call("/usr/sbin/ip","-j","-6","route","show"))
        if not isinstance(rows,list) or any(r.get("dst")=="default" for r in rows):
            raise ValueError("Unexpected IPv6 default route")

    def observed(self):
        result={}
        for family,binary in (("ipv4","/usr/sbin/iptables"),("ipv6","/usr/sbin/ip6tables")):
            rows=self.call(binary,"-w","2","-t","raw","-S","OUTPUT").splitlines()
            result[family]=tuple(tuple(shlex.split(row)[2:]) for row in rows if row.startswith("-A OUTPUT "))
        return result

    def install(self):
        self.routes()
        observed=self.observed()
        if any(rule in observed[family] for family,rules in self.boundary.rules().items() for rule in rules):
            raise ValueError("Existing DNS rules require reconciliation")
        for family,binary in (("ipv4","/usr/sbin/iptables"),("ipv6","/usr/sbin/ip6tables")):
            for rule in reversed(self.boundary.rules()[family]):
                self.call(binary,"-w","2","-t","raw","-I","OUTPUT","1",*rule)
        self.verify()

    def verify(self):
        self.routes()
        observed=self.observed()
        self.boundary.verify_prefixes(observed)
        for family,rules in self.boundary.rules().items():
            if any(observed[family].count(rule)!=1 for rule in rules):
                raise ValueError("Duplicate DNS rule")
        return True


def boot_shape(state,binding,docker,deny,*,clock=time.time,monotonic=time.monotonic,
               sleep=time.sleep,nonce=lambda:secrets.token_hex(16)):
    if (os.geteuid()!=0 or type(docker) is not ShapeDocker or load_binding(state)!=binding
            or binding.run!=docker.plan.run or binding.until!=docker.plan.until
            or deny.binding!=docker.plan.boundary):
        raise ValueError("Exact deny-only boot scope required")
    plan=docker.plan
    runtime=DockerRuntime(binding,docker.command)
    limit=monotonic()+max(0,min(180,binding.until-clock()))
    def budget(maximum):
        left=min(binding.until-clock(),limit-monotonic(),maximum)
        if left<=0:raise TimeoutError("Boot deadline")
        return left
    def check_db():
        deny.verify()
        docker.verify("network",binding.private_network,"private")
        docker.verify("network",binding.egress_network,"egress")
        docker.verify("container",binding.proxy,"proxy")
        obj=runtime._inspect(binding.database,"database")
        verify_compact_container(obj,"database")
        networks=obj["NetworkSettings"]["Networks"]
        if (obj["State"]["Status"]!="running" or obj["State"]["Running"] is not True
                or len(networks)!=1 or any(v["NetworkID"]!=binding.private_network
                   or v["IPAddress"]!=plan.database_private for v in networks.values())
                or obj["HostConfig"]["PortBindings"] or obj["HostConfig"]["PublishAllPorts"]
                or any(m.get("Type")=="volume" for m in obj["Mounts"])):
            raise ValueError("Database boundary mismatch")
        return obj["State"]["Pid"]
    deny.verify()
    docker.topology(binding.private_network,binding.egress_network,binding.database,binding.proxy)
    require_capacity(COMPACT_LAB)
    docker.call(["container","start",binding.database],timeout=budget(15))
    pid=check_db()
    dns=PrivateDnsGuard(pid,plan)
    try:
        dns.install()
        while True:
            if check_db()!=pid:raise ValueError("Database restarted")
            dns.verify()
            p=docker.command(["container","exec",binding.database,"healthcheck.sh","--connect","--innodb_initialized"],timeout=budget(5))
            if p.returncode==0:break
            budget(1);sleep(.5)
        for mode,maximum in (("bootstrap",90),("doctor",30)):
            if check_db()!=pid:raise ValueError("Database restarted")
            dns.verify()
            require_capacity(COMPACT_LAB,active=("database",))
            attempt=nonce()
            ident=docker.call(worker_args(binding,plan,mode,attempt),timeout=budget(10))
            if not ID.fullmatch(ident):raise ValueError("Worker create uncertain")
            obj=runtime._inspect(ident,"worker")
            try:
                _check_worker(obj,binding,plan,mode,attempt)
                dns.verify()
                output=docker.call(["container","start","--attach",ident],timeout=budget(maximum))
                obj=runtime._inspect(ident,"worker")
                if obj["State"]["Status"]!="exited" or obj["State"]["ExitCode"]!=0:
                    raise RuntimeError("Reader boot failed")
                if mode=="doctor" and output!="LIVE_CANDIDATE_BOOT_PASS":
                    raise ValueError("Doctor evidence missing")
                budget(1)
            finally:
                runtime._remove(ident,"worker")
        if check_db()!=pid:raise ValueError("Database restarted")
        dns.verify()
        return {"database":"healthy","reader":"bootstrapped","doctor":"passed",
                "dns":"blocked","proxy":"not-started","provider_calls":0}
    finally:
        dns.close()
