"""Manual Windows/WSL synthetic stress probe; never uses operational BAB."""
import argparse
import shutil
import json
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

import bab
import bbr
import bbr_fs

WORKER = """
import sys, json, time
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1])
import bab, bbr
root, gate, ready, fixture = map(Path, sys.argv[2:6])
mode = sys.argv[6]
raw = fixture.read_bytes()
value = json.loads(raw)
ready.touch()
deadline = time.monotonic() + 40
while not gate.exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("start gate")
    time.sleep(.01)
if mode == "import":
    status = bbr.import_envelope(raw, root=root, now=datetime.now(timezone.utc), apply=True)["status"]
else:
    try:
        bab.send_message(root, "A0", "A2", "request", value["subject"], value["content"],
                         message_id=value["id"], correlation_id=value["correlation_id"])
        status = "published"
    except FileExistsError:
        status = "duplicate-rejected"
print(json.dumps({"status": status}))
"""

def wslpath(path):
    return subprocess.check_output(["wsl", "--exec", "wslpath", "-a", path.as_posix()],
                                   text=True, timeout=20).strip()

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def run_round(folder, mode, scripts, linux_scripts):
    folder.mkdir()
    root = folder / "bus"
    bab.init_bus(root, agents=["A0", "A2"])
    gate = folder / "start"
    fixture = folder / "fixture.json"
    ready = [folder / "windows-ready", folder / "wsl-ready"]
    now = datetime.now(timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    value = dict(schema=bbr.SCHEMA, id=str(uuid.uuid4()), correlation_id=str(uuid.uuid4()),
                 sender="A0", recipient="A2", type="request", subject="Synthetic race",
                 content="Offline fixture", created_at=now.strftime(fmt),
                 expires_at=(now+timedelta(hours=1)).strftime(fmt))
    fixture.write_text(json.dumps(value), encoding="utf-8")
    bbr.validate_envelope(fixture.read_bytes(), now=now)
    commands = [
        [sys.executable, "-c", WORKER, str(scripts), str(root), str(gate), str(ready[0]), str(fixture), mode],
        ["wsl", "--exec", "python3", "-c", WORKER, linux_scripts,
         *[wslpath(p) for p in (root, gate, ready[1], fixture)], mode]]
    processes = []
    try:
        for cmd in commands:
            processes.append(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        deadline = time.monotonic()+30
        while not all(p.exists() for p in ready):
            require(time.monotonic()<deadline, "workers not ready")
            for proc in processes:
                if proc.poll() is not None:
                    raise RuntimeError(str(proc.communicate()))
            time.sleep(.01)
        gate.touch()
        statuses = []
        for proc in processes:
            out, err = proc.communicate(timeout=90)
            if proc.returncode != 0:
                print(json.dumps({"round": folder.name,
                                  "worker": processes.index(proc),
                                  "parent_exists": root.is_dir(),
                                  "mutex_exists": (root / ".messages.lock.mutex").exists(),
                                  "entries": sorted(p.name for p in root.iterdir()) if root.is_dir() else []}),
                      file=sys.stderr)
            require(proc.returncode == 0, err)
            statuses.append(json.loads(out)["status"])
        expected = ["already-imported", "imported"] if mode == "import" else ["duplicate-rejected", "published"]
        require(sorted(statuses)==expected, str(statuses))
        files = list(root.rglob("*-"+value["id"]+".json"))
        messages, invalid = bab.read_inbox(root, "A2")
        require(len(files)==1 and len(messages)==1 and not invalid, "message custody mismatch")
        require(messages[0]["id"]==value["id"] and messages[0]["correlation_id"]==value["correlation_id"], "identity mismatch")
        receipts = list((root/"bbr-receipts").glob("*.json"))
        require(len(receipts)==(1 if mode=="import" else 0), "receipt count mismatch")
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()

def main():
    require(sys.platform=="win32", "run from Windows Python")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-root", type=Path, default=Path.home(),
                        help="Existing shared Windows directory for synthetic fixtures")
    args = parser.parse_args()
    parent = bbr_fs.check_path(args.temp_root)
    require(parent.is_dir(), "temporary parent must exist")
    scripts = Path(__file__).resolve().parent
    linux_scripts = wslpath(scripts)
    tmp = Path(tempfile.mkdtemp(prefix="bbr-cross-os-", dir=parent))
    try:
        bab.validate_root(Path(tmp))
        subprocess.run(["wsl", "--exec", "test", "-d", wslpath(Path(tmp))],
                       check=True, timeout=20)
        for mode in ("import", "publish"):
            for i in range(20):
                run_round(Path(tmp)/f"{mode}-{i}", mode, scripts, linux_scripts)
                print(f"PASS: {mode} {i+1}/20", flush=True)
    except BaseException:
        print(f"FAIL: synthetic evidence retained at {tmp}", file=sys.stderr)
        raise
    else:
        shutil.rmtree(tmp)
    print("PASS: 40/40 cross-OS rounds")

if __name__ == "__main__":
    main()
