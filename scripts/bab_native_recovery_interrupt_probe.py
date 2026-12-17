"""Synthetic native Windows process termination at real repair write boundaries."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import bab
import bab_native_recovery as recovery

PHASES = ("before-temp", "after-fsync", "before-replace", "after-replace", "before-unlock")

def worker(base, phase):
    root = base / "bus"
    target = bab.state_path(root, "A1")
    raw = (base / "request.json").read_bytes()
    digest = (base / "digest").read_text()
    original_temp = bab._write_temp
    original_replace = os.replace
    original_write = bab.write_json_atomic
    def temp(directory, payload):
        if Path(directory) == target.parent and phase == "before-temp":
            os._exit(71)
        result = original_temp(directory, payload)
        if Path(directory) == target.parent and phase == "after-fsync":
            os._exit(71)
        return result
    def replace(source, destination, *args, **kwargs):
        if Path(destination) == target and phase == "before-replace":
            os._exit(71)
        result = original_replace(source, destination, *args, **kwargs)
        if Path(destination) == target and phase == "after-replace":
            os._exit(71)
        return result
    def write(path, payload):
        original_write(path, payload)
        if Path(path) == target and phase == "before-unlock":
            os._exit(71)
    bab._write_temp = temp
    os.replace = replace
    bab.write_json_atomic = write
    recovery.apply(root, raw, digest, authorized=True)
    raise RuntimeError("interruption boundary not reached")

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    evidence = Path(tempfile.mkdtemp(prefix="bab-repair-interrupt-"))
    print("EVIDENCE_DIR="+str(evidence), flush=True)
    for phase in PHASES:
        base = evidence / phase
        base.mkdir()
        root = base / "bus"
        bab.init_bus(root)
        args = dict(sender="A1", recipient="A2", message_type="request",
                    subject="Synthetic", content="Synthetic", priority="normal",
                    references=[], correlation_id=str(uuid.uuid4()), message_id=str(uuid.uuid4()))
        _, message = bab.send_message(root, **args)
        original_message = message.read_bytes()
        target = bab.state_path(root, "A1")
        state = bab.read_state(root, "A1")
        state.update(last_activity="2000-01-01T00:00:00Z", updated_at="2000-01-01T00:00:00Z")
        bab.write_json_atomic(target, state)
        original = target.read_bytes()
        raw = json.dumps(dict(schema="bab-native-writer-v1", operation="send", args=args)).encode()
        plan = recovery.preview(root, raw)
        if plan["status"] != "review-required":
            raise RuntimeError("unexpected plan")
        (base/"request.json").write_bytes(raw)
        (base/"digest").write_text(plan["plan_sha256"])
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                               "--worker", str(base), phase], capture_output=True, timeout=90)
        (base/"stdout").write_bytes(child.stdout)
        (base/"stderr").write_bytes(child.stderr)
        if child.returncode != 71:
            raise RuntimeError("unexpected worker exit: "+str(child.returncode))
        after = phase in ("after-replace", "before-unlock")
        actual = bab.read_state(root, "A1")
        if actual != (plan["plan"]["proposed_state"] if after else state):
            raise RuntimeError("unexpected persisted state")
        if not after and target.read_bytes() != original:
            raise RuntimeError("original state bytes changed")
        if message.read_bytes() != original_message or len(list(bab.inbox_dir(root,"A2").glob("*.json"))) != 1:
            raise RuntimeError("message custody changed")
        guards = list(root.rglob("*.mutex"))
        if {p.name for p in guards} != {".agents.lock.mutex",".messages.lock.mutex",".state.lock.mutex"} or len(guards)!=3:
            raise RuntimeError("unexpected guard inventory")
        temps = list(target.parent.glob(".tmp-*"))
        expected_temps = int(phase in ("after-fsync","before-replace"))
        if len(temps)!=expected_temps:
            raise RuntimeError("unexpected temporary file inventory")
        if temps and json.loads(temps[0].read_bytes()) != plan["plan"]["proposed_state"]:
            raise RuntimeError("temporary payload mismatch")
        if recovery.preview(root,raw)["status"] != "blocked":
            raise RuntimeError("abandoned guards did not block preview")
        print(phase+" PASS state="+("repaired" if after else "original")+" guards=3 temps="+str(len(temps)),flush=True)
    print("5/5 INTERRUPTIONS PASS; evidence retained")

if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--worker":
        worker(Path(sys.argv[2]),sys.argv[3])
    else:
        main()
