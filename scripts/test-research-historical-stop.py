#!/usr/bin/env python3
"""Real nftables historical guard rehearsal; only on disposable hosted CI."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_stop import persist_intent, EmergencyStop
from intelligence.research_live_historical_stop import reconcile


def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("Disposable hosted runner required")
    with tempfile.TemporaryDirectory(prefix="bk-history-") as root:
        entries=[]
        for i,run in enumerate(("pilot-1234123412341234","pilot-5678567856785678")):
            path=Path(root)/str(i);path.mkdir(mode=0o700)
            bridge="bk-e"+run[-8:]
            binding=EgressBinding(bridge,"eth0",f"10.232.{71+i}.0/24",
                                  f"10.232.{71+i}.2","8.8.8.8",run)
            persist_intent(path,binding)
            digest=hashlib.sha256((path/"current.json").read_bytes()).hexdigest()
            entries.append((path,digest,run,bridge))
        tables=["bk_stop_"+x[2][-16:] for x in entries]
        before=subprocess.check_output(["/usr/sbin/nft","list","tables"])
        if any(t.encode() in before for t in tables):raise ValueError("Existing fixture tables")
        bad=[entries[0],(entries[1][0],"0"*64,*entries[1][2:])]
        try:reconcile(bad,restore=True)
        except ValueError:pass
        else:raise RuntimeError("Bad historical digest admitted")
        if subprocess.check_output(["/usr/sbin/nft","list","tables"])!=before:
            raise RuntimeError("Invalid manifest mutated firewall")
        # D2b, restore-only: both intents absent (before window B6 places
        # them) passes without touching nft only on the restore path;
        # verify-only fails closed. Exactly one absent fails in both modes.
        absent=[(Path(root)/f"absent-{i}","0"*64,run,"bk-e"+run[-8:])
                for i,run in enumerate(("pilot-1234123412341234","pilot-5678567856785678"))]
        assert reconcile(absent,restore=True)==[]
        try:reconcile(absent)
        except ValueError:pass
        else:raise RuntimeError("Absent historical intents admitted in verify-only")
        if subprocess.check_output(["/usr/sbin/nft","list","tables"])!=before:
            raise RuntimeError("Absent historical intents mutated firewall")
        for partial in ((entries[0],absent[1]),(absent[0],entries[1])):
            for restore in (True,False):
                try:reconcile(partial,restore=restore)
                except ValueError:pass
                else:raise RuntimeError("Partial historical intents admitted")
        if subprocess.check_output(["/usr/sbin/nft","list","tables"])!=before:
            raise RuntimeError("Partial historical intents mutated firewall")
        # Presence detection propagates non-FileNotFoundError lstat failures
        # (PermissionError is simulated in the unit suite; root bypasses mode
        # bits here, so exercise the real not-a-directory failure instead).
        afile=Path(root)/"afile";afile.write_bytes(b"x")
        notdir=[(afile/"stop","0"*64,"pilot-1234123412341234","bk-e12341234"),absent[1]]
        for restore in (True,False):
            try:reconcile(notdir,restore=restore)
            except NotADirectoryError:pass
            else:raise RuntimeError("Not-a-directory historical state not propagated")
        if subprocess.check_output(["/usr/sbin/nft","list","tables"])!=before:
            raise RuntimeError("Not-a-directory historical state mutated firewall")
        # D2b: a present but malformed intent fails closed before mutation.
        malformed=[]
        for i,run in enumerate(("pilot-1234123412341234","pilot-5678567856785678")):
            path=Path(root)/f"malformed-{i}";path.mkdir(mode=0o700)
            raw=b"not-json";(path/"current.json").write_bytes(raw)
            os.chmod(path/"current.json",0o600)
            malformed.append((path,hashlib.sha256(raw).hexdigest(),run,"bk-e"+run[-8:]))
        for restore in (True,False):
            try:reconcile(malformed,restore=restore)
            except ValueError:pass
            else:raise RuntimeError("Malformed historical intents admitted")
        if subprocess.check_output(["/usr/sbin/nft","list","tables"])!=before:
            raise RuntimeError("Malformed historical intents mutated firewall")
        assert reconcile(entries,restore=True)==tables
        assert reconcile(entries)==tables
        for t in tables:
            subprocess.run(["/usr/sbin/nft","delete","table","inet",t],check=True)
        assert reconcile(entries,restore=True)==tables
        assert reconcile(entries,restore=True)==tables
        for t in tables:
            subprocess.run(["/usr/sbin/nft","delete","table","inet",t],check=True)
        assert subprocess.check_output(["/usr/sbin/nft","list","tables"])==before
        print("REAL_HISTORICAL_STOP_RESTORE_PASS",flush=True)


if __name__=="__main__":main()
