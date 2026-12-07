"""Consume a private owner-side cost projection offline.

Byte digests and freshness are integrity checks, not authentication or a
lease. The caller must use a trusted local CLI transport, and reproject the
selected revision immediately before any future publication/use. No network,
filesystem output, dispatch, spend, store mutation or scoring decision.
"""
import argparse
import json
import re
import sys
import time

from .observed_market import digest, unique
from .observed_economics import prepare

SCHEMA = "bakata-local-cost-handoff-v1"
MAX_PACKET = 131072
MAX_REVIEW_BYTES = 16384
MAX_AGE = 60
FIELDS = {"schema", "exported_at", "snapshot", "revision_id", "review_payload",
          "review_payload_sha256", "commercial_authorized", "dispatch_authorized",
          "spend_authorized"}
HEX = re.compile(r"[0-9a-f]{64}")


def _constant(_):
    raise ValueError("Nonfinite number")


def consume(raw, *, now):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET:
        raise ValueError("Handoff size")
    if type(now) is not int or not 0 < now < 4102444800:
        raise ValueError("Clock")
    packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=_constant)
    if type(packet) is not dict or set(packet) != FIELDS or packet["schema"] != SCHEMA:
        raise ValueError("Handoff contract")
    for flag in ("commercial_authorized", "dispatch_authorized", "spend_authorized"):
        if packet[flag] is not False:
            raise ValueError("Scope")
    exported = packet["exported_at"]
    if type(exported) is not int or not 0 < exported <= now or now-exported > MAX_AGE:
        raise ValueError("Handoff age")
    for key in ("revision_id", "review_payload_sha256"):
        if type(packet[key]) is not str or not HEX.fullmatch(packet[key]):
            raise ValueError("Handoff digest")
    payload = packet["review_payload"]
    if (type(payload) is not str or not 0 < len(payload.encode("utf-8")) <= MAX_REVIEW_BYTES
            or digest(payload) != packet["review_payload_sha256"]):
        raise ValueError("Review bytes")
    review = json.loads(payload, object_pairs_hook=unique, parse_constant=_constant)
    if (type(review) is not dict or review.get("review_ref") != packet["revision_id"]
            or type(review.get("reviewer_ref")) is not str
            or not re.fullmatch(r"wp-user-[1-9][0-9]{0,19}", review["reviewer_ref"])):
        raise ValueError("Review identity")
    # Recompute at the consumption clock. The result remains unverified, and
    # no inputs or evidence refs are emitted by the CLI except variant_ref
    # already present in the engine output, which we deliberately omit.
    unit = prepare(packet["snapshot"], review, now=now)
    if review["reviewed_at"] > exported or packet["snapshot"]["requested_at"] > exported:
        raise ValueError("Future relative to export")
    del unit["variant_ref"]
    return {"schema": "bakata-local-cost-calculation-v1",
            "exported_at": exported, "consumed_at": now,
            "revision_id": packet["revision_id"],
            "review_payload_sha256": packet["review_payload_sha256"],
            "handoff_sha256": digest(raw.decode("utf-8")),
            "transport_verified": False, "live_revision_verified": False,
            "commercial_authorized": False, "dispatch_authorized": False,
            "spend_authorized": False, "unit": unit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        result = consume(sys.stdin.buffer.read(MAX_PACKET+1), now=int(time.time()))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(1, "Cost handoff refused; review locally.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
