"""Production-specific historical stop restoration, never opens egress.

Only the two reviewed audit intents are admitted. The primary guarded stop
remains independent. Fail closed if immutable evidence or rules drift.
D2b exception, restore-only: when neither intent has been placed yet, the
restore path alone passes as not-provisioned and touches nothing; every
verify-only caller requires both verified intents. Exactly one present
intent fails closed in both modes.
"""
import hashlib
import json
from pathlib import Path
import os

from .research_live_stop import EmergencyStop, load_intent

ENTRIES=(
    (Path("/var/lib/bakata-research/guarded-boot-audit-c8c018e/state/stop"),
     "9fc6f0c7ddbd084172147180d8723db94ff44964fa7df88708a8959861d34a30",
     "pilot-12345678c8c018ec","bk-ec8c018ec"),
    (Path("/var/lib/bakata-research/guarded-rehearsal-kill-audit/stop"),
     "fca91e3cce231b03dd7859d4a7345bc22fcd4c9689bb8a1824234d95f4dada0f",
     "pilot-ba10709353aeea50","bk-e53aeea50"),
)


def validated(entries,allow_absent=False):
    # D2b, restore-only exception, mirroring the presence detection in
    # research_live_guarded_boot_stop.restore_guard: before the historical
    # intents are placed (window B6), the restore path alone may treat the
    # absence of every pinned intent as a clean not-provisioned state and
    # touch nothing. Verify-only callers (allow_absent=False, the default)
    # require both intents. A partial pair is ambiguous evidence and fails
    # closed in both modes, as does any present-but-invalid intent below.
    # Presence is detected with lstat() catching only FileNotFoundError;
    # PermissionError, NotADirectoryError and other OSError propagate.
    present=[]
    for state,_,_,_ in entries:
        try:
            state.lstat()
        except FileNotFoundError:
            present.append(False)
        else:
            present.append(True)
    if not any(present):
        if allow_absent:return []
        raise ValueError("Historical stop intents absent")
    if not all(present):
        raise ValueError("Partial historical stop intents")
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
    # Only the restore path tolerates a wholly absent pair.
    stops=validated(entries,allow_absent=restore)
    for stop in stops:
        if restore:stop.close()
        else:stop.verify()
    for stop in stops:stop.verify()
    return [stop.table for stop in stops]


def production(*,restore=False):
    if os.geteuid()!=0:
        raise ValueError("Exact production host required")
    from .production_host import verify
    verify()
    from .reader_admission import verify as verify_reader
    verify_reader()
    return reconcile(ENTRIES,restore=restore)


if __name__=="__main__":
    tables=production(restore=True)
    state="historical-stop-restored" if tables else "historical-stop-not-provisioned"
    print(json.dumps({"state":state,"tables":tables},sort_keys=True))
