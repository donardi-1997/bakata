"""Synthetic-only boot/doctor of a staged, closed-network runtime.

No capture, provider credential, live proxy startup or production activation.
The caller owns the lifecycle lock and the enclosing staged teardown.
"""
import secrets
import time

from .research_live_recovery import load_binding
from .research_live_staging import StageDocker, ID, verify_compact_network, verify_compact_container
from .research_live_resources import COMPACT_LAB, memory_args, require_capacity
from .research_live_launcher import WORKER_TMPFS
from .research_live_supervisor import DockerRuntime


def worker_args(binding, plan, mode, attempt):
    if (mode not in ("bootstrap","doctor") or len(attempt)!=32
            or any(c not in "0123456789abcdef" for c in attempt)
            or binding.run!=plan.run or binding.worker_image!=plan.worker_image):
        raise ValueError("Synthetic bootstrap/doctor scope required")
    return ["create","--pull=never","--name","bk-pilot-page-"+attempt,
        "--network","container:"+binding.database,"--restart=no","--read-only","--ipc","private",
        "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
        "--tmpfs","/var/www/html:rw,nosuid,nodev,noexec,size=16m,mode=0755",
        "--user","33:33","--cap-drop","ALL","--security-opt","no-new-privileges",
        "--pids-limit","64",*memory_args(COMPACT_LAB,"worker"),"--cpus",".75","--log-driver","none",
        *plan.label_args("worker"),"--label","bakata.pilot.attempt="+attempt,
        "--mount","type=bind,src="+str(binding.root/"db-password")+
            ",dst=/run/bakata-private/db-password,readonly",
        "-e","BAKATA_RESEARCH_LIVE_PILOT=1",binding.worker_image,mode]


def _check_worker(obj,binding,plan,mode,attempt):
    cfg=obj["Config"]
    host=obj["HostConfig"]
    if (obj["State"]["Status"]!="created" or obj["State"]["Running"] is not False
            or cfg["Cmd"]!=[mode] or cfg["Entrypoint"]!=["/bin/sh","/opt/bakata/run-live.sh"]
            or cfg["User"]!="33:33" or cfg["Tty"] or cfg["OpenStdin"]
            or cfg["Labels"].get("bakata.pilot.attempt")!=attempt
            or any(cfg["Labels"].get(k)!=v for k,v in plan.labels("worker").items())
            or host["NetworkMode"]!="container:"+binding.database
            or host["ReadonlyRootfs"] is not True or host["Privileged"]
            or host["CapAdd"] or "ALL" not in (host["CapDrop"] or [])
            or host["PortBindings"] or host["PublishAllPorts"]
            or host["LogConfig"]["Type"]!="none"
            or host.get("Memory")!=COMPACT_LAB.worker*1024*1024
            or host.get("MemorySwap")!=COMPACT_LAB.worker*1024*1024
            or host.get("NanoCpus")!=750000000 or host.get("PidsLimit")!=64
            or host.get("IpcMode")!="private" or (host.get("Tmpfs") or {})!=WORKER_TMPFS
            or host.get("PidMode") not in ("",None) or host.get("Devices") or host.get("DeviceRequests")
            or not any(v in ("no-new-privileges","no-new-privileges:true") for v in (host.get("SecurityOpt") or []))
            or host["RestartPolicy"]["Name"] not in ("","no")):
        raise ValueError("Synthetic worker inspection mismatch")
    temporary=[m for m in obj["Mounts"] if m.get("Type")=="tmpfs"]
    if (any(m.get("Destination") not in WORKER_TMPFS for m in temporary)
            or len({m.get("Destination") for m in temporary})!=len(temporary)):
        raise ValueError("Unexpected bootstrap temporary mount")
    mounts=[m for m in obj["Mounts"] if m.get("Type")!="tmpfs"]
    if (len(mounts)!=1 or mounts[0].get("Type")!="bind"
            or mounts[0].get("Source")!=str(binding.root/"db-password")
            or mounts[0].get("Destination")!="/run/bakata-private/db-password"
            or mounts[0].get("RW") is not False):
        raise ValueError("Unexpected bootstrap storage")
    env=cfg["Env"] or []
    if (env.count("BAKATA_RESEARCH_LIVE_PILOT=1")!=1
            or any(v.split("=",1)[0] in ("BAKATA_LIVE_PAGE_MODE","BAKATA_RESEARCH_FIXTURE",
                "BAKATA_DROPIFY_SANDBOX","BAKATA_PILOT_RUN","BAKATA_PILOT_STORE") for v in env)):
        raise ValueError("Unexpected bootstrap environment")


def boot_and_doctor(state,binding,docker,*,clock=time.time,monotonic=time.monotonic,
                    sleep=time.sleep,nonce=lambda:secrets.token_hex(16)):
    if (type(docker) is not StageDocker or load_binding(state)!=binding
            or binding.run!=docker.plan.run or binding.until!=docker.plan.until):
        raise ValueError("Exact durable staged binding required")
    plan=docker.plan
    limit=monotonic()+max(0,min(180,binding.until-clock()))
    runtime=DockerRuntime(binding,docker.command)

    def budget(maximum):
        left=min(binding.until-clock(),limit-monotonic(),maximum)
        if left<=0:
            raise TimeoutError("Synthetic boot deadline")
        return left

    def check_db():
        verify_compact_network(docker.verify("network",binding.private_network,"private"))
        verify_compact_network(docker.verify("network",binding.egress_network,"egress"))
        verify_compact_container(docker.verify("container",binding.proxy,"proxy"),"proxy")  # must stay stopped
        obj=runtime._inspect(binding.database,"database")
        verify_compact_container(obj,"database")
        if (obj["State"]["Status"]!="running" or obj["State"]["Running"] is not True
                or {v["NetworkID"] for v in obj["NetworkSettings"]["Networks"].values()}!={binding.private_network}
                or "/var/lib/mysql" not in (obj["HostConfig"]["Tmpfs"] or {})
                or any(m.get("Type")=="volume" for m in obj["Mounts"])):
            raise ValueError("Synthetic database boundary mismatch")

    # No start before both networks, containers and the manifest are verified.
    budget(5)
    require_capacity(COMPACT_LAB)
    verify_compact_network(docker.verify("network",binding.private_network,"private"))
    verify_compact_network(docker.verify("network",binding.egress_network,"egress"))
    verify_compact_container(docker.verify("container",binding.proxy,"proxy"),"proxy")
    verify_compact_container(docker.verify("container",binding.database,"database"),"database")
    docker.call(["container","start",binding.database],timeout=budget(15))
    while True:
        check_db()
        result=docker.command(["container","exec",binding.database,
            "healthcheck.sh","--connect","--innodb_initialized"],timeout=budget(5))
        if result.returncode==0:
            break
        budget(1)
        sleep(.5)

    for mode,maximum in (("bootstrap",90),("doctor",30)):
        check_db()
        require_capacity(COMPACT_LAB,active=("database",))
        attempt=nonce()
        ident=docker.call(worker_args(binding,plan,mode,attempt),timeout=budget(10))
        if not ID.fullmatch(ident):
            raise RuntimeError("Synthetic worker creation uncertain")
        obj=runtime._inspect(ident,"worker")
        try:
            _check_worker(obj,binding,plan,mode,attempt)
            require_capacity(COMPACT_LAB,active=("database",))
            output=docker.call(["container","start","--attach",ident],timeout=budget(maximum))
            budget(1)
            obj=runtime._inspect(ident,"worker")
            if obj["State"]["Status"]!="exited" or obj["State"]["ExitCode"]!=0:
                raise RuntimeError("Synthetic worker failed")
            if mode=="doctor" and output!="LIVE_CANDIDATE_BOOT_PASS":
                raise RuntimeError("Doctor evidence missing")
        finally:
            runtime._remove(ident,"worker")
    check_db()
    return {"database":"healthy","wordpress":"bootstrapped",
            "doctor":"passed","proxy":"not-started","provider_calls":0}
