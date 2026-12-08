"""Sign a bounded calculation return from the local cost handoff.

Only the trusted operator-side calculator may hold the dedicated key.
No signing of imported results, no network or authorization.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time

from .observed_cost_handoff import consume, MAX_PACKET

DOMAIN = b"bakata-cost-return-v1\x00"


def sign(raw, *, now, key):
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("Dedicated return key required")
    result = consume(raw, now=now)
    unit = result["unit"]
    payload = {
        "schema": "bakata-observed-cost-return-v1",
        "revision_id": result["revision_id"],
        "review_payload_sha256": result["review_payload_sha256"],
        "exported_at": result["exported_at"], "calculated_at": now,
        **{k: unit[k] for k in ("identity", "observed_at", "observation_digest",
                               "request_id", "valid_until", "currency", "unit", "status",
                               "missing_inputs", "contribution_minor", "margin_pct",
                               "unit_break_even_ad_cost_minor")},
        "commercial_authorized": False, "dispatch_authorized": False,
        "spend_authorized": False,
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    mac = hmac.new(key, DOMAIN + serialized.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"payload": serialized, "mac": mac}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        secret = os.environ.get("BAKATA_COST_RETURN_KEY_HEX", "")
        if not re.fullmatch(r"[0-9a-f]{64}", secret):
            raise ValueError("Key unavailable")
        result = sign(sys.stdin.buffer.read(MAX_PACKET+1), now=int(time.time()), key=bytes.fromhex(secret))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(1, "Cost result refused; review locally.\n")
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
