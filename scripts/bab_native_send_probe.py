"""Windows-launched synthetic native send integration probe."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import uuid
import bab
import bab_native_client as client

def main():
    if os.name != "nt":
        raise RuntimeError("Windows required")
    with tempfile.TemporaryDirectory(prefix="bab-native-send-") as td:
        root = Path(td)
        bab.init_bus(root)
        receiver = Path(__file__).with_name("bab_native_writer.py").resolve()
        args = dict(sender="A1", recipient="A2", message_type="request",
                    subject="Synthetic request", content="Synthetic content",
                    message_id=str(uuid.uuid4()))
        options = dict(executable=sys.executable, receiver=str(receiver), root=td)
        first = client.send(**options, args=args)
        assert first["id"] == args["message_id"]
        try:
            client.send(**options, args=args)
        except client.Unconfirmed:
            pass
        else:
            raise RuntimeError("duplicate accepted")
        second = dict(args, message_type="broadcast", recipient="*", message_id=str(uuid.uuid4()))
        result = client.send(**options, args=second)
        assert result["message"]["recipient"] == "*"
        exe = Path(sys.executable)
        linux_exe = "/mnt/" + exe.drive[0].lower() + exe.as_posix()[2:]
        scripts = receiver.parent
        linux_scripts = "/mnt/" + scripts.drive[0].lower() + scripts.as_posix()[2:]
        third = dict(args, message_id=str(uuid.uuid4()))
        payload = dict(options, executable=linux_exe, args=third)
        code = ("import sys,json; sys.path.insert(0,sys.argv[1]); "
                "import bab_native_client as c; print(json.dumps(c.send(**json.load(sys.stdin))))")
        proc = subprocess.run(["wsl.exe", "--exec", "python3", "-c", code, linux_scripts],
                              input=json.dumps(payload), text=True, capture_output=True, timeout=150)
        if proc.returncode:
            raise RuntimeError("WSL delegation failed: " + proc.stderr)
        assert json.loads(proc.stdout)["id"] == third["message_id"]
        for ident in (args["message_id"], second["message_id"], third["message_id"]):
            matches = [p for p in root.rglob("*.json") if ident in p.name]
            assert len(matches) == 1, "unexpected message count"
        assert not list(root.rglob("*.mutex"))
        print("NATIVE SEND: direct, duplicate, broadcast, WSL delegation, custody PASS")

if __name__ == "__main__":
    main()
