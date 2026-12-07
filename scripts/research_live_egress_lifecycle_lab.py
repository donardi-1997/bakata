"""Root-only, disconnected kernel lifecycle rehearsal. No Docker, AWS or provider I/O.

Run ONLY inside a fresh disposable network namespace via unshare --net.
A separate synthetic state directory is supplied and kept as audit evidence.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_egress_lifecycle import EgressLifecycle
from intelligence.research_live_supervisor import supervise

IP="/usr/sbin/ip"
NFT="/usr/sbin/nft"


def run(args):
    return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          timeout=6,check=True).stdout.decode().strip()


def main(state):
    if os.geteuid()!=0 or os.readlink("/proc/self/ns/net")==os.readlink("/proc/1/ns/net"):
        raise ValueError("Disposable network namespace required")
    if len(run([IP,"-o","link","show"]).splitlines())!=1:
        raise ValueError("Fresh disconnected namespace required")
    if json.loads(run([NFT,"-j","list","tables"]))["nftables"][1:]:
        raise ValueError("Fresh kernel tables required")
    if state.parent!=Path("/var/lib/bakata-research") or not state.name.startswith("lifecycle-audit-"):
        raise ValueError("Dedicated audit directory required")
    for binary in ("/usr/sbin/iptables","/usr/sbin/ip6tables"):
        run([binary,"-w","2","-N","DOCKER-USER"])
        run([binary,"-w","2","-I","FORWARD","1","-j","DOCKER-USER"])
    binding=EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                          "10.252.217.2","8.8.8.8","pilot-0123456789abcdef")
    root=state/"runs"/binding.run
    root.mkdir(parents=True,mode=0o700)
    guard=EgressLifecycle(state,root,binding,until=int(time.time())+120)
    guard.prepare()
    print("DUAL_GUARD_PREPARED",flush=True)
    # Only a dummy interface, no external route or real provider endpoint.
    run([IP,"link","add",binding.bridge,"type","dummy"])
    def verified():
        return ("default" not in run([IP,"-4","route","show"])
                and "default" not in run([IP,"-6","route","show"])
                and len(run([IP,"-o","link","show"]).splitlines())==2)
    guard.grant(verify_runtime=verified)
    assert guard.observe()>0
    assert (root/"egress-grant.claim").is_file()
    print("EXACT_ACTIVE_KERNEL_LEASE_VERIFIED",flush=True)
    events=[]
    class Runtime:
        binding=SimpleNamespace(run=guard.binding.run,until=guard.until)
        def observe(self):events.append("observe")
        def remove_fixed(self,role):
            assert guard.stop.verify()
            events.append(role)
        def remove_workers(self):events.append("workers")
        def confirm_absent(self):events.append("inventory")
    result=supervise(Runtime(),SimpleNamespace(poll=lambda:0),guard.until,
                     terminate=lambda child:events.append("coordinator"),egress=guard)
    assert result["egress"]=="closed"
    assert events==["observe","proxy","coordinator","workers","database","inventory"]
    assert guard.stop.verify()
    print("SUPERVISOR_EMERGENCY_DROP_BEFORE_CLEANUP_PASS",flush=True)
    try:guard.grant(verify_runtime=verified)
    except ValueError:pass
    else:raise AssertionError("Replay permitted")
    fresh=EgressLifecycle(state,root,binding,until=guard.until)
    try:fresh.grant(verify_runtime=verified)
    except ValueError:pass
    else:raise AssertionError("Stopped intent reopened")
    assert fresh.stop.verify()
    print("PERSISTENT_STOP_AND_REPLAY_DENIAL_PASS",flush=True)
    run([IP,"link","del",binding.bridge])
    print("ISOLATED_LIFECYCLE_PASS",flush=True)


if __name__=="__main__":
    if len(sys.argv)!=2:
        raise SystemExit("Exact audit directory required")
    main(Path(sys.argv[1]))
