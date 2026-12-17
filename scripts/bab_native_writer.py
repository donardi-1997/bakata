"""Candidate native BAB writer. Not wired into the operational CLI."""
import argparse
import json
import os
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bab
import bbr_fs

LIMIT = 65536
FIELDS = {"sender", "recipient", "message_type", "subject", "content",
          "priority", "references", "correlation_id", "message_id"}

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result

def decode(raw):
    if len(raw) > LIMIT:
        raise ValueError("request too large")
    request = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if type(request) is not dict or set(request) != {"schema", "operation", "args"}:
        raise ValueError("invalid request")
    if request["schema"] != "bab-native-writer-v1" or request["operation"] != "send":
        raise ValueError("unsupported operation")
    args = request["args"]
    if type(args) is not dict or set(args) != FIELDS:
        raise ValueError("invalid arguments")
    for key in FIELDS - {"references"}:
        if type(args[key]) is not str:
            raise ValueError("invalid argument type")
        args[key].encode("utf-8")
    if type(args["references"]) is not list or any(type(v) is not str for v in args["references"]):
        raise ValueError("invalid references")
    for value in args["references"]:
        value.encode("utf-8")
    if str(uuid.UUID(args["message_id"])) != args["message_id"]:
        raise ValueError("invalid message id")
    if not args["correlation_id"]:
        raise ValueError("correlation required")
    if len(args["subject"]) > bab.MAX_SUBJECT:
        raise ValueError("subject too long")
    return args

def execute(root, args):
    if os.name != "nt":
        raise ValueError("native Windows required")
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("absolute root required")
    root = bab.validate_root(bbr_fs.check_tree(root))
    with bab._pin_windows_directory(root, create=False):
        bbr_fs.check_tree(root)
        message, target = bab.send_message(root, **args)
    return {"status": "published", "id": message["id"], "message": message,
            "path": str(target)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    options = parser.parse_args()
    try:
        args = decode(sys.stdin.buffer.read(LIMIT + 1))
    except (ValueError, TypeError, RecursionError):
        print(json.dumps({"status": "rejected"}))
        return 2
    try:
        result = execute(options.root, args)
    except (OSError, ValueError, RuntimeError, TypeError):
        # A send can publish before its state update fails. Never imply no write.
        print(json.dumps({"status": "unconfirmed", "id": args["message_id"]}))
        return 3
    print(json.dumps(result, ensure_ascii=True))
    return 0

if __name__ == "__main__":
    sys.exit(main())
