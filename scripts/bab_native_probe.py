"""Synthetic native writer transport probe; not an operational BAB endpoint."""
import json
import os
import sys
import uuid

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
        if request["schema"] != "bab-native-probe-v1" or request["operation"] != "ping":
            raise ValueError("unsupported operation")
        if type(request["id"]) is not str or str(uuid.UUID(request["id"])) != request["id"]:
            raise ValueError("invalid request id")
        print(json.dumps({"schema": "bab-native-probe-v1", "id": request["id"],
                          "status": "ok", "platform": os.name}, sort_keys=True))
        return 0
    except (ValueError, TypeError, RecursionError):
        print(json.dumps({"status": "rejected"}))
        return 2

if __name__ == "__main__":
    sys.exit(main())
