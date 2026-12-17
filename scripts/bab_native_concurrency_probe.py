"""Windows-only synthetic shared-root test. No operational BAB access."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import bab

def worker(root, ident):
    root = Path(root)
    if root.parent != Path(tempfile.gettempdir()) or not root.name.startswith("bab-native-shared-"):
        raise ValueError("not a synthetic root")
    if str(uuid.UUID(ident)) != ident:
        raise ValueError("invalid UUID")
    record = {"id": ident, "schema": "bab-native-shared-v1"}
    target = root / (ident + ".json")
    with bab.file_lock(root / ".probe.lock"):
        try:
            bab.publish_json(target, record)
            status = "published"
        except FileExistsError:
            status = "duplicate"
        if json.loads(target.read_text(encoding="utf-8")) != record:
            raise RuntimeError("record mismatch")
    print(json.dumps({"id": ident, "status": status, "platform": os.name}))

def main():
    if os.name != "nt":
        raise RuntimeError("Windows native required")
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        worker(sys.argv[2], sys.argv[3])
        return
    if len(sys.argv) != 1:
        raise ValueError("unexpected arguments")
    with tempfile.TemporaryDirectory(prefix="bab-native-shared-") as td:
        root = Path(td)
        ids = [str(uuid.uuid4()) for _ in range(20)]
        def run(job):
            ident, via_wsl = job
            command = [sys.executable, str(Path(__file__).resolve()), "--worker", td, ident]
            if via_wsl:
                executable = Path(sys.executable)
                linux_exe = "/mnt/" + executable.drive[0].lower() + executable.as_posix()[2:]
                command = ["wsl.exe", "--exec", linux_exe, *command[1:]]
            result = subprocess.run(command, capture_output=True, text=True, timeout=90, check=True)
            response = json.loads(result.stdout)
            if response.get("id") != ident or response.get("platform") != "nt":
                raise RuntimeError("worker identity mismatch")
            return response
        jobs = [(ident, via_wsl) for ident in ids for via_wsl in (False, True)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(run, jobs))
        for ident in ids:
            statuses = sorted(r["status"] for r in results if r["id"] == ident)
            if statuses != ["duplicate", "published"]:
                raise RuntimeError("unexpected publication count")
            if json.loads((root / (ident + ".json")).read_text(encoding="utf-8")) != {"id": ident, "schema": "bab-native-shared-v1"}:
                raise RuntimeError("persisted record mismatch")
        if len(list(root.glob("*.json"))) != 20 or (root / ".probe.lock.mutex").exists():
            raise RuntimeError("unexpected final custody")
        print(json.dumps({"requests": len(results), "published": 20, "duplicates": 20, "persisted": 20, "mutex_released": True, "status": "PASS"}))

if __name__ == "__main__":
    main()
