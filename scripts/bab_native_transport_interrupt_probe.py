"""Synthetic transport interruption; never terminates a WSL distribution."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
import bab

def linux_path(path):
    p = Path(path)
    return "/mnt/" + p.drive[0].lower() + p.as_posix()[2:]

def wait_file(path, timeout=30):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("synthetic phase marker missing")
        time.sleep(.05)

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    td = tempfile.mkdtemp(prefix="bab-native-disconnect-")
    print("EVIDENCE_DIR=" + td, flush=True)
    try:
        root = Path(td) / "bus"
        bab.init_bus(root)
        ident = str(uuid.uuid4())
        scripts = Path(__file__).resolve().parent
        # Test-only wrapper delays the real receiver while the WSL caller exits.
        wrapper = Path(td) / "wrapper.py"
        wrapper.write_text(
            "import sys,time,runpy\n"
            "from pathlib import Path\n"
            "base=Path(__file__).parent\n"
            "try:\n"
            " (base/'pid').write_text(str(__import__('os').getpid()))\n"
            " (base/'ready').touch()\n"
            " deadline=time.monotonic()+30\n"
            " while not (base/'release').exists():\n"
            "  if time.monotonic()>deadline: raise TimeoutError()\n"
            "  time.sleep(.05)\n"
            " sys.argv[0]=" + repr(str(scripts / "bab_native_writer.py")) + "\n"
            " runpy.run_path(sys.argv[0],run_name='__main__')\n"
            "finally:\n"
            " (base/'done').touch()\n", encoding="utf-8")
        request = dict(schema="bab-native-writer-v1", operation="send",
                       args=dict(sender="A1",recipient="A2",message_type="request",
                                 subject="Synthetic",content="Synthetic disconnect",
                                 priority="normal",references=[],correlation_id=ident,message_id=ident))
        payload = json.dumps(request)
        # The Linux caller launches Windows Python, waits for its ready marker,
        # then terminates itself without waiting for the native child.
        code = """import os,subprocess,sys,time
from pathlib import Path
base=Path(sys.argv[5]).parent
with (base/'native.stdout').open('wb') as out, (base/'native.stderr').open('wb') as err:
    p=subprocess.Popen(sys.argv[1:4]+['--root',sys.argv[4]],stdin=subprocess.PIPE,stdout=out,stderr=err)
p.stdin.write(sys.stdin.buffer.read()); p.stdin.close()
deadline=time.monotonic()+30
while not Path(sys.argv[5]).exists():
    if time.monotonic()>deadline: raise TimeoutError()
    time.sleep(.05)
os._exit(71)
"""
        result = subprocess.run(["wsl.exe","--exec","python3","-c",code,
                                 linux_path(sys.executable),"-I",str(wrapper),
                                 str(root),linux_path(Path(td)/"ready")],
                                input=payload,text=True,capture_output=True,timeout=45)
        if result.returncode != 71:
            raise RuntimeError("caller did not reach interruption phase")
        (Path(td)/"release").touch()
        try:
            wait_file(Path(td)/"done")
        except TimeoutError:
            pid = (Path(td)/"pid").read_text() if (Path(td)/"pid").exists() else ""
            print("NATIVE_PID=" + pid)
            if pid.isdigit():
                subprocess.run(["tasklist.exe", "/FI", "PID eq " + pid], check=False)
            for name in ("native.stdout", "native.stderr"):
                p = Path(td)/name
                print(name + ": " + (p.read_text(errors="replace")[:4096] if p.exists() else "missing"))
            print("MESSAGE_COUNT=" + str(len([p for p in root.rglob("*.json") if ident in p.name])))
            print("MUTEX_COUNT=" + str(len(list(root.rglob("*.mutex")))))
            raise
        matches = [p for p in root.rglob("*.json") if ident in p.name]
        if len(matches)!=1 or json.loads(matches[0].read_text(encoding="utf-8"))["id"]!=ident:
            raise RuntimeError("unexpected persisted result")
        if list(root.rglob("*.mutex")):
            raise RuntimeError("unexpected mutex")
        print(json.dumps({"caller_exit":71,"persisted":1,"mutex_released":True,"status":"PASS"}))

    finally:
        print("Synthetic evidence retained at " + td)

if __name__=="__main__":
    main()
