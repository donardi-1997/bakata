"""Synthetic native writer transport probe; not an operational BAB endpoint."""
import json
import os
import sys
import uuid
import tempfile
from pathlib import Path
import bab

LIMIT = 4096

def main():
    if os.name != "nt":
        return 2
    try:
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("oversized request")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if type(request) is not dict or set(request) != {"schema", "operation", "id"}:
            raise ValueError("invalid request fields")
        if request["schema"] != "bab-native-probe-v1" or request["operation"] not in ("ping", "transaction"):
            raise ValueError("unsupported operation")
        if type(request["id"]) is not str or str(uuid.UUID(request["id"])) != request["id"]:
            raise ValueError("invalid request id")
        if request["operation"] == "transaction":
            with tempfile.TemporaryDirectory(prefix="bab-native-probe-") as td:
                root = Path(td)
                target = root / "record.json"
                record = {"id": request["id"], "schema": "bab-native-probe-record-v1"}
                with bab.file_lock(root / ".probe.lock"):
                    bab.publish_json(target, record)
                    if json.loads(target.read_text(encoding="utf-8")) != record:
                        raise ValueError("record verification failed")
                    try:
                        bab.publish_json(target, record)
                    except FileExistsError:
                        pass
                    else:
                        raise ValueError("duplicate publication accepted")
                if (root / ".probe.lock.mutex").exists():
                    raise ValueError("mutex not released")
                print(json.dumps({"schema": "bab-native-probe-v1",
                                  "id": request["id"], "status": "ok",
                                  "platform": os.name, "published": True,
                                  "duplicate_rejected": True, "released": True}))
                return 0
        print(json.dumps({"schema": "bab-native-probe-v1", "id": request["id"],
                          "status": "ok", "platform": os.name}, sort_keys=True))
        return 0
    except (ValueError, TypeError, RecursionError, OSError, RuntimeError):
        print(json.dumps({"status": "rejected"}))
        return 2

if __name__ == "__main__":
    sys.exit(main())
