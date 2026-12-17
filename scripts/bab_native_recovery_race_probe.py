"""Synthetic Windows-only concurrent repair probe."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
import bab
import bab_native_recovery as recovery

def worker(base, index):
    root = base / "bus"
    raw = (base / "request.json").read_bytes()
    digest = (base / "digest").read_text()
    (base / ("ready-" + index)).touch()
    deadline = time.monotonic() + 30
    while not (base / "go").exists():
        if time.monotonic() > deadline:
            raise TimeoutError("gate missing")
        time.sleep(.01)
    try:
        result = recovery.apply(root,raw,digest,authorized=True)
    except ValueError as exc:
        result = {"status":"rejected","reason":str(exc)}
    print(json.dumps(result),flush=True)

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    evidence = Path(tempfile.mkdtemp(prefix="bab-repair-race-"))
    print("EVIDENCE_DIR=" + str(evidence),flush=True)
    for i in range(20):
        base = evidence / str(i)
        base.mkdir()
        root = base / "bus"
        bab.init_bus(root)
        args = dict(sender="A1",recipient="A2",message_type="request",
                    subject="Synthetic",content="Synthetic",priority="normal",
                    references=[],correlation_id=str(uuid.uuid4()),message_id=str(uuid.uuid4()))
        _,path = bab.send_message(root,**args)
        original = path.read_bytes()
        state = bab.read_state(root,"A1")
        state.update(last_activity="2000-01-01T00:00:00Z",updated_at="2000-01-01T00:00:00Z")
        bab.write_json_atomic(bab.state_path(root,"A1"),state)
        raw = json.dumps(dict(schema="bab-native-writer-v1",operation="send",args=args)).encode()
        plan = recovery.preview(root,raw)
        (base/"request.json").write_bytes(raw)
        (base/"digest").write_text(plan["plan_sha256"])
        children = []
        try:
            for index in ("0","1"):
                children.append(subprocess.Popen([sys.executable,str(Path(__file__).resolve()),
                    "--worker",str(base),index],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
            deadline = time.monotonic()+30
            while not all((base/("ready-"+j)).exists() for j in ("0","1")):
                if time.monotonic()>deadline or any(p.poll() is not None for p in children):
                    raise RuntimeError("worker readiness failed")
                time.sleep(.01)
            (base/"go").touch()
            results=[]
            for j,p in enumerate(children):
                out,err=p.communicate(timeout=90)
                (base/("stdout-"+str(j))).write_text(out)
                (base/("stderr-"+str(j))).write_text(err)
                if p.returncode:
                    raise RuntimeError("worker failed: "+err)
                results.append(json.loads(out))
            if sorted(r["status"] for r in results)!=["rejected","state-repaired"]:
                raise RuntimeError("unexpected outcomes: "+repr(results))
            if path.read_bytes()!=original or len(list(bab.inbox_dir(root,"A2").glob("*.json")))!=1:
                raise RuntimeError("message changed")
            if bab.read_state(root,"A1")!=plan["plan"]["proposed_state"] or list(root.rglob("*.mutex")):
                raise RuntimeError("state or guard mismatch")
            print("ROUND "+str(i+1)+" PASS",flush=True)
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
    print("20/20 RACES PASS; evidence retained")

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--worker":
        worker(Path(sys.argv[2]),sys.argv[3])
    else:
        main()
