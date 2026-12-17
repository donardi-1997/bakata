"""Synthetic Windows crash probe; never accepts an operational root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import bab

def worker(root, phase, ident):
    root = Path(root)
    if root.parent != Path(tempfile.gettempdir()) or not root.name.startswith("bab-native-crash-"):
        raise ValueError("invalid synthetic root")
    if str(uuid.UUID(ident)) != ident:
        raise ValueError("invalid id")
    if phase == "before":
        os._exit(71)
    with bab.file_lock(root / ".probe.lock", timeout=2):
        if phase == "locked":
            os._exit(72)
        target = root / (ident + ".json")
        record = {"id": ident}
        try:
            bab.publish_json(target, record)
        except FileExistsError:
            if json.loads(target.read_text(encoding="utf-8")) != record:
                raise RuntimeError("record conflict")
        if phase == "published":
            os._exit(73)
    if phase != "replay":
        raise ValueError("invalid phase")

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    if len(sys.argv) == 5 and sys.argv[1] == "--worker":
        worker(*sys.argv[2:])
        return
    if len(sys.argv) != 1:
        raise ValueError("unexpected arguments")
    for phase, code in (("before", 71), ("locked", 72), ("published", 73)):
        with tempfile.TemporaryDirectory(prefix="bab-native-crash-") as td:
            root = Path(td)
            ident = str(uuid.uuid4())
            guard = root / ".probe.lock.mutex"
            target = root / (ident + ".json")
            def run(mode):
                return subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                       "--worker", td, mode, ident],
                                      capture_output=True, timeout=20)
            result = run(phase)
            if result.returncode != code or guard.exists() != (phase != "before") or target.exists() != (phase == "published"):
                raise RuntimeError("unexpected crash custody")
            if target.exists() and json.loads(target.read_text(encoding="utf-8")) != {"id": ident}:
                raise RuntimeError("corrupt record")
            if guard.exists():
                blocked = run("replay")
                if blocked.returncode == 0 or b"TimeoutError" not in blocked.stderr or not guard.is_dir():
                    raise RuntimeError("abandoned guard not preserved")
                # Only this isolated harness owns the root; both children have exited.
                guard.rmdir()
            if run("replay").returncode != 0 or run("replay").returncode != 0:
                raise RuntimeError("replay failed")
            if list(root.glob("*.json")) != [target] or guard.exists() or json.loads(target.read_text(encoding="utf-8")) != {"id": ident}:
                raise RuntimeError("final custody mismatch")
            print(json.dumps({"phase": phase, "crash_exit": code, "replay": "PASS"}))
    print("NATIVE CRASH: 3/3 PASS")

if __name__ == "__main__":
    main()
