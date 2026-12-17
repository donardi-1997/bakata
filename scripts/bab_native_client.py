"""Explicit candidate transport; no automatic CLI delegation."""
import json
from pathlib import Path, PureWindowsPath
import subprocess
import uuid
import bab_native_writer as writer

class Unconfirmed(RuntimeError):
    pass

def send(*, executable, receiver, root, args, timeout=120):
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file() or executable.suffix.lower() != ".exe":
        raise ValueError("explicit Windows executable required")
    for path in (receiver, root):
        p = PureWindowsPath(path)
        if not p.is_absolute() or len(p.drive) != 2 or ".." in p.parts:
            raise ValueError("absolute Windows drive path required")
    if PureWindowsPath(receiver).name != "bab_native_writer.py":
        raise ValueError("unexpected receiver")
    args = dict(args)
    args.setdefault("message_id", str(uuid.uuid4()))
    args.setdefault("correlation_id", str(uuid.uuid4()))
    args.setdefault("priority", "normal")
    args.setdefault("references", [])
    raw = json.dumps({"schema": "bab-native-writer-v1", "operation": "send",
                      "args": args}, ensure_ascii=True).encode("utf-8")
    writer.decode(raw)
    ident = args["message_id"]
    try:
        result = subprocess.run([str(executable), "-I", str(receiver), "--root", str(root)],
                                input=raw, capture_output=True, timeout=timeout, check=False)
        if result.returncode != 0 or len(result.stdout) > writer.LIMIT * 2:
            raise Unconfirmed(ident)
        response = json.loads(result.stdout.decode("utf-8"), object_pairs_hook=writer.unique)
        if type(response) is not dict or set(response) != {"status", "id", "message", "path"}:
            raise Unconfirmed(ident)
        if response["status"] != "published" or response["id"] != ident:
            raise Unconfirmed(ident)
        message = response["message"]
        writer.bab.validate_message(message)
        for key, value in args.items():
            field = {"message_id": "id", "message_type": "type"}.get(key, key)
            if field == "recipient" and args["message_type"] == "broadcast":
                value = "*"
            if message[field] != value:
                raise Unconfirmed(ident)
        target = PureWindowsPath(response["path"])
        if not target.is_relative_to(PureWindowsPath(root)) or ".." in target.parts:
            raise Unconfirmed(ident)
        return response
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise Unconfirmed(ident) from exc
