"""Synthetic only: classify caller loss at deterministic native write phases."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
import bab

def linux(path):
    p = Path(path)
    return "/mnt/" + p.drive[0].lower() + p.as_posix()[2:]

def worker(base, phase, ident):
    root = base / "bus"
    def pause():
        (base / "pid").write_text(str(os.getpid()))
        (base / "ready").touch()
        deadline = time.monotonic() + 60
        while not (base / "release").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("release missing")
            time.sleep(.05)
    if phase == "before":
        pause()
    with bab.file_lock(root / ".probe.lock"):
        if phase == "locked":
            pause()
        bab.publish_json(root / (ident + ".json"), {"id": ident})
        if phase == "published":
            pause()
    (base / "done").touch()

CALLER = """import os,subprocess,sys,time
from pathlib import Path
base=Path(sys.argv[5])
with (base/'stdout').open('wb') as out,(base/'stderr').open('wb') as err:
    p=subprocess.Popen(sys.argv[1:5]+sys.argv[6:],stdin=subprocess.DEVNULL,stdout=out,stderr=err)
deadline=time.monotonic()+30
while not (base/'ready').exists():
    if time.monotonic()>deadline: raise TimeoutError('ready missing')
    time.sleep(.05)
os._exit(71)
"""

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    evidence = Path(tempfile.mkdtemp(prefix="bab-phase-disconnect-"))
    print("EVIDENCE_DIR=" + str(evidence), flush=True)
    for phase in ("before", "locked", "published"):
        base = evidence / phase
        base.mkdir()
        root = base / "bus"
        root.mkdir()
        ident = str(uuid.uuid4())
        result = subprocess.run(["wsl.exe","--exec","python3","-c",CALLER,
                                 linux(sys.executable),str(Path(__file__).resolve()),
                                 "--worker",str(base),linux(base),phase,ident],
                                timeout=45)
        if result.returncode != 71:
            raise RuntimeError("caller phase not reached")
        (base / "release").touch()
        pid = int((base / "pid").read_text())
        # Wait for native exit using a Windows process handle, not PID polling.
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
        target = root / (ident + ".json")
        guard = root / ".probe.lock.mutex"
        persisted = target.exists()
        done = (base / "done").exists()
        locked = guard.exists()
        if persisted and json.loads(target.read_text()) != {"id":ident}:
            raise RuntimeError("record mismatch")
        if len(list(root.glob("*.json"))) != int(persisted):
            raise RuntimeError("unexpected record")
        if phase == "published" and not persisted:
            raise RuntimeError("published record lost")
        if done and (not persisted or locked):
            raise RuntimeError("inconsistent completion")
        if not done and phase in ("locked","published") and not locked:
            raise RuntimeError("unexpected missing guard; inspect evidence")
        print(json.dumps(dict(phase=phase,persisted=persisted,guard=locked,
                              done=done,status="classified")),flush=True)
    print("PHASE CLASSIFICATION PASS; evidence retained")

if __name__ == "__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--worker":
        worker(Path(sys.argv[2]),sys.argv[3],sys.argv[4])
    else:
        main()
