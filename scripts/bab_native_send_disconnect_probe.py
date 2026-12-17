"""Synthetic full-send interruption through WSL interop."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
import bab
import bab_native_writer as writer
import bab_native_reconcile as reconcile
from bab_native_phase_disconnect_probe import linux, CALLER

def worker(base, phase, ident):
    raw = (base / "request.json").read_bytes()
    args = writer.decode(raw)
    assert args["message_id"] == ident
    def pause():
        (base / "pid").write_text(str(os.getpid()))
        (base / "ready").touch()
        deadline = time.monotonic() + 60
        while not (base / "release").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("release missing")
            time.sleep(.05)
    publish = bab.publish_json
    touch = bab.touch_agent
    def wrapped_publish(path, payload):
        if payload.get("id") == ident and phase == "locked":
            pause()
        result = publish(path, payload)
        if payload.get("id") == ident and phase == "published":
            pause()
        return result
    def wrapped_touch(root, agent):
        if phase == "before-state":
            pause()
        result = touch(root, agent)
        if phase == "after-state":
            pause()
        return result
    bab.publish_json = wrapped_publish
    bab.touch_agent = wrapped_touch
    writer.execute(base / "bus", args)
    (base / "done").touch()

def wait_exit(pid):
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE,wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x00100000,False,pid)
    if handle:
        try:
            if k.WaitForSingleObject(handle,30000) != 0:
                raise RuntimeError("native exit not confirmed")
        finally:
            k.CloseHandle(handle)
    elif ctypes.get_last_error() != 87:
        raise RuntimeError("cannot establish native exit")

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    evidence = Path(tempfile.mkdtemp(prefix="bab-send-disconnect-"))
    print("EVIDENCE_DIR=" + str(evidence), flush=True)
    for phase in ("locked","published","before-state","after-state"):
        base = evidence / phase
        base.mkdir()
        root = base / "bus"
        bab.init_bus(root)
        state_path = bab.state_path(root, "A1")
        baseline = bab.read_state(root, "A1")
        baseline["last_activity"] = "2000-01-01T00:00:00Z"
        baseline["updated_at"] = "2000-01-01T00:00:00Z"
        bab.validate_state(baseline)
        bab.write_json_atomic(state_path, baseline)
        before = state_path.read_bytes()
        (base / "state-before.json").write_bytes(before)
        ident = str(uuid.uuid4())
        args = dict(sender="A1",recipient="A2",message_type="request",
                    subject="Synthetic",content="Synthetic content",priority="normal",
                    references=[],correlation_id=str(uuid.uuid4()),message_id=ident)
        raw = json.dumps(dict(schema="bab-native-writer-v1",operation="send",args=args)).encode()
        (base / "request.json").write_bytes(raw)
        result = subprocess.run(["wsl.exe","--exec","python3","-c",CALLER,
                                 linux(sys.executable),str(Path(__file__).resolve()),
                                 "--worker",str(base),linux(base),phase,ident],timeout=45)
        if result.returncode != 71:
            raise RuntimeError("caller phase not reached")
        (base / "release").touch()
        wait_exit(int((base / "pid").read_text()))
        observed = reconcile.inspect(root,raw)
        done = (base / "done").exists()
        expected = "published" if done or phase in ("before-state","after-state") else "recovery-required"
        count = int(done or phase != "locked")
        if observed["status"] != expected or observed["count"] != count:
            raise RuntimeError("unexpected reconciliation: " + repr(observed))
        if observed["replay_authorized"] or observed["agent_state_confirmed"]:
            raise RuntimeError("unsafe confirmation")
        after = state_path.read_bytes()
        (base / "state-after.json").write_bytes(after)
        state = bab.read_state(root, "A1")
        changed = after != before
        expected_change = done or phase == "after-state"
        if changed != expected_change:
            raise RuntimeError("unexpected agent state mutation")
        if expected_change:
            if state["last_activity"] < observed["message"]["timestamp"] or state["updated_at"] < state["last_activity"]:
                raise RuntimeError("agent timestamps inconsistent")
            if {k:v for k,v in state.items() if k not in ("last_activity","updated_at")} != {k:v for k,v in baseline.items() if k not in ("last_activity","updated_at")}:
                raise RuntimeError("unrelated agent state changed")
        print(json.dumps(dict(phase=phase,done=done,state_changed=changed,status=observed["status"],
                              count=count,guards=observed["guards"])),flush=True)
    print("FULL SEND PHASE CLASSIFICATION PASS")

if __name__ == "__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--worker":
        worker(Path(sys.argv[2]),sys.argv[3],sys.argv[4])
    else:
        main()
