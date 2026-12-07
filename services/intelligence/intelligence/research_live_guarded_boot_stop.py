"""Restore the guarded rehearsal's independent stop before Docker starts.

No Docker access, provider traffic, credentials, grants or firewall removal.
Only the fixed deny-only rehearsal state is handled, never audit directories
or the separate live-egress state. Missing/ambiguous intent fails closed.
"""
import json
import os
import sys

from .research_live_guarded_recovery import STATE
from .research_live_recovery import _directory
from .research_live_stop import EmergencyStop, load_intent


def restore_guard(state):
    if os.geteuid()!=0:
        raise ValueError("Trusted boot stop required")
    try:
        state.lstat()
    except FileNotFoundError:
        return {"state":"not-provisioned","provider_calls":0}
    _directory(state,0,0,0o700)
    stop_state=state/"stop"
    try:
        stop_state.lstat()
    except FileNotFoundError:
        # Empty state or a lock left before the stop intent is safe:
        # the controller cannot create resources before persisting it.
        if any(p.name!="lifecycle.lock" for p in state.iterdir()):
            raise ValueError("Guarded state without emergency intent")
        return {"state":"not-started","provider_calls":0}
    # Do not parse shape/binding first: corrupt metadata must not prevent
    # closing the independently recorded bridge. load_intent checks ownership.
    boundary=load_intent(stop_state)
    result=EmergencyStop(boundary).close()
    return {**result,"provider_calls":0}


def main():
    if len(sys.argv)!=1:
        raise ValueError("Fixed boot stop invocation required")
    print(json.dumps(restore_guard(STATE),sort_keys=True))


if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Guarded boot stop unconfirmed; preserve evidence",file=sys.stderr)
        raise SystemExit(1) from None
