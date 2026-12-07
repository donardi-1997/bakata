"""Manual one-shot systemd rehearsal. Never grants live egress."""
from contextlib import closing
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_shape import ShapePlan,ShapeDocker,stage_shape
from intelligence.research_live_shape_boot import boot_shape
from intelligence.research_live_guarded_boot import boot_guarded_proxy
from intelligence.research_live_guarded_recovery import STATE,recover_guarded
from intelligence.research_live_stop import EmergencyStop,persist_intent
from intelligence.research_live_host_firewall import DenyAdapter
from intelligence.research_live_recovery import _directory,_sync_directory
from intelligence.research_live_launcher import _private_path
from intelligence.research_live_resources import COMPACT_LAB,require_capacity
from research_live_staged_service import lifecycle
from research_live_pki import packages

APPROVAL=Path("/etc/bakata/research/candidate-images-47883755047.json")
IMAGES=("sha256:8176f7d5ba029b82f25768770746b18cc44750c0e886a3ffd78f9a90dc078b2d",
        "sha256:f459edd2b372c1269e7c05bc28f2f079a26ea91322dbf4a886e9f33e0919c586",
        "sha256:64cbd5e92ca12d06dc333cbc8c1ba6cfcf66d7c2fe63a8c7378a784702139dbd")


def read_candidate():
    _directory(APPROVAL.parent,0,0,0o700)
    _private_path(APPROVAL,directory=False,uid=0,gid=0,mode=0o600)
    if APPROVAL.stat().st_size>4096:raise ValueError("Oversize approval")
    data=json.loads(APPROVAL.read_text())
    if (data.get("verified") is not True or data.get("scope")!="synthetic-only"
            or data.get("source_run")!="47883755047"
            or tuple(data["images"][k] for k in ("worker","database","proxy"))!=IMAGES):
        raise ValueError("Exact synthetic candidate required")
    return IMAGES


def call(*args):
    p=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL,timeout=8,check=True,
                     env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    if len(p.stdout)>1024*1024:raise ValueError("Host inventory exceeds limit")
    return p.stdout.decode()


def verify_host(boundary,private):
    nets=[ipaddress.ip_network(boundary.subnet),ipaddress.ip_network(private)]
    routes=json.loads(call("/usr/sbin/ip","-j","-4","route","show","table","all"))
    defaults=[r for r in routes if r.get("dst")=="default"]
    if len(defaults)!=1 or defaults[0].get("dev")!=boundary.uplink:return False
    for r in routes:
        if r.get("dst") and r["dst"]!="default" and any(n.overlaps(ipaddress.ip_network(r["dst"],strict=False)) for n in nets):return False
    for ident in call("/usr/bin/docker","--host","unix:///var/run/docker.sock","network","ls","-q","--no-trunc").splitlines():
        rows=json.loads(call("/usr/bin/docker","--host","unix:///var/run/docker.sock","network","inspect",ident))
        if len(rows)!=1 or rows[0]["Id"]!=ident:return False
        for cfg in rows[0]["IPAM"].get("Config") or []:
            if cfg.get("Subnet"):
                n=ipaddress.ip_network(cfg["Subnet"])
                if n.version==4 and any(x.overlaps(n) for x in nets):return False
    return True


def run_once(state):
    images=read_candidate()
    with lifecycle(state):
        # Never reuse the fixed one-shot service state or a prior bridge.
        if any((state/n).exists() or (state/n).is_symlink() for n in ("stop","runs","shape-intent.json","current.json")):
            raise ValueError("Existing rehearsal evidence; no replay")
        require_capacity(COMPACT_LAB)
        run="pilot-"+secrets.token_hex(8)
        boundary=EgressBinding("bk-e"+run[-8:],"ens5","10.252.227.0/24","10.252.227.2","8.8.8.8",run)
        private="10.252.228.0/24"
        if not verify_host(boundary,private):raise ValueError("Host routes or networks conflict")
        stop_state=state/"stop";stop_state.mkdir(mode=0o700);_sync_directory(state)
        persist_intent(stop_state,boundary)
        stop=EmergencyStop(boundary);stop.close()
        runs=state/"runs";runs.mkdir(mode=0o700);_sync_directory(state)
        root=runs/run;root.mkdir(mode=0o700);_sync_directory(runs)
        gate=root/"proxy-gate";gate.mkdir(mode=0o755);gate.chmod(0o755);_sync_directory(root)
        until=int(time.time())+270
        # ExecStopPost is the independent recovery owner, including SIGKILL.
        # Normal exit also runs it; all durable intent remains for audit.
        with packages(root,run,until) as pki,closing(PilotLedger.initialize(
                root/"ledger.sqlite",policy(run,"7",1,1,until,"synthetic","a"*64),
                now=int(time.time()))) as ledger:
            os.chown(ledger.path,0,33);ledger.path.chmod(0o640)
            pw=root/"db-password"
            fd=os.open(pw,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o400)
            with os.fdopen(fd,"w") as f:
                f.write(secrets.token_hex(32));f.flush();os.fchown(f.fileno(),33,33);os.fsync(f.fileno())
            plan=ShapePlan(boundary,private,"10.252.228.3","10.252.228.2",until,*images,root,pki/"client",guarded_proxy=True)
            docker=ShapeDocker(plan);deny=DenyAdapter(boundary)
            binding=stage_shape(state,plan,docker,deny,verify_host=lambda:verify_host(boundary,private))
            try:
                first=boot_shape(state,binding,docker,deny)
                stop.verify()
                second=boot_guarded_proxy(state,binding,docker,deny,ledger)
                stop.verify()
                if ledger.status()["state"]!="ready" or first["provider_calls"] or second["provider_calls"]:
                    raise ValueError("Unexpected reservation")
                print(json.dumps({"boot":first,"proxy":second},sort_keys=True),flush=True)
            finally:
                # On ordinary exit recover before temporary PKI context exits.
                # On abrupt termination ExecStopPost reads the durable intent.
                recover_guarded(state)


def main():
    if os.geteuid()!=0 or len(sys.argv)!=2 or sys.argv[1] not in ("run","recover"):
        raise ValueError("Fixed service invocation required")
    if sys.argv[1]=="run":
        run_once(STATE)
    else:
        with lifecycle(STATE):
            # No resources can exist until the stop intent was persisted.
            if not (STATE/"stop").exists():
                if any((STATE/n).exists() for n in ("runs","shape-intent.json","current.json")):
                    raise ValueError("Missing emergency intent")
                print('{"state":"not-started"}')
            else:print(json.dumps(recover_guarded(STATE),sort_keys=True))


if __name__=="__main__":
    try:main()
    except Exception:
        print("Guarded service blocked or uncertain; preserve all evidence",file=sys.stderr)
        raise SystemExit(1) from None
