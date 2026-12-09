"""Production-specific historical stop restoration, never opens egress.

Only the two reviewed audit intents are admitted. The primary guarded stop
remains independent. Fail closed if immutable evidence or rules drift.
"""
import hashlib
import json
from pathlib import Path
import os
import subprocess

from .research_live_stop import EmergencyStop, load_intent

HOST="ip-172-26-0-229"
ENTRIES=(
    (Path("/var/lib/bakata-research/guarded-boot-audit-c8c018e/state/stop"),
     "9fc6f0c7ddbd084172147180d8723db94ff44964fa7df88708a8959861d34a30",
     "pilot-12345678c8c018ec","bk-ec8c018ec"),
    (Path("/var/lib/bakata-research/guarded-rehearsal-kill-audit/stop"),
     "fca91e3cce231b03dd7859d4a7345bc22fcd4c9689bb8a1824234d95f4dada0f",
     "pilot-ba10709353aeea50","bk-e53aeea50"),
)


def validated(entries):
    result=[]
    for state,digest,run,bridge in entries:
        # The trusted state loader checks directory ownership, mode and file
        # metadata. Hash before/after loading, reject unexpected identity.
        path=state/"current.json"
        before=path.lstat()
        binding=load_intent(state)
        raw=path.read_bytes()
        after=path.lstat()
        if ((before.st_dev,before.st_ino,before.st_mtime_ns,before.st_size)!=
            (after.st_dev,after.st_ino,after.st_mtime_ns,after.st_size)
                or hashlib.sha256(raw).hexdigest()!=digest
                or binding.run!=run or binding.bridge!=bridge
                or load_intent(state)!=binding):
            raise ValueError("Historical stop intent mismatch")
        result.append(EmergencyStop(binding))
    if len({stop.table for stop in result})!=len(result):
        raise ValueError("Duplicate historical stop table")
    return result


def reconcile(entries,*,restore=False):
    # Validate every pinned intent before any firewall mutation.
    stops=validated(entries)
    for stop in stops:
        if restore:stop.close()
        else:stop.verify()
    for stop in stops:stop.verify()
    return [stop.table for stop in stops]


def production(*,restore=False):
    if os.geteuid()!=0 or subprocess.check_output(
            ["/usr/bin/hostname"],timeout=5).decode().strip()!=HOST:
        raise ValueError("Exact production host required")
    return reconcile(ENTRIES,restore=restore)


if __name__=="__main__":
    print(json.dumps({"state":"historical-stop-restored","tables":production(restore=True)},sort_keys=True))
