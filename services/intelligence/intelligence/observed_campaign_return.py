"""Signed local COD scenario return; never accepts precomputed metrics."""
import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time

from .observed_cost_handoff import consume, MAX_PACKET, _constant
from .observed_cost_return import sign as sign_unit
from .observed_campaign import prepare_campaign
from .observed_market import digest, unique

DOMAIN = b"bakata-campaign-return-v1\x00"
MAX_INPUT = 262144
METRICS = ("expected_net_test_floor_minor", "max_break_even_cpa_minor",
           "max_target_cpa_minor", "max_loss_cap_cpa_minor", "max_orders_under_loss_cap",
           "planned_ad_spend_minor", "worst_case_test_loss_minor",
           "loss_cap_respected_in_model", "status", "reasons")


def sign(raw, assumptions, *, now, key):
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("Dedicated key required")
    # Reuse exact unit projection; verify input before decoding its review.
    consume(raw, now=now)
    unit = json.loads(sign_unit(raw, now=now, key=key)["payload"])
    packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    review = json.loads(packet["review_payload"], object_pairs_hook=unique)
    report = prepare_campaign(packet["snapshot"], review, assumptions, now=now)
    campaign = report["campaign"]
    assumptions_payload = json.dumps(assumptions, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False)
    if len(assumptions_payload.encode("utf-8")) > 8192:
        raise ValueError("Assumption size")
    unit.update(schema="bakata-observed-campaign-return-v1",
                assumptions_payload=assumptions_payload,
                assumption_sha256=digest(assumptions_payload),
                campaign_valid_until=report["valid_until"],
                campaign_status=campaign["status"],
                scenarios={name: {k: row[k] for k in METRICS}
                           for name, row in campaign["scenarios"].items()})
    payload = json.dumps(unit, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"payload": payload, "mac": hmac.new(key, DOMAIN+payload.encode("utf-8"), hashlib.sha256).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT+1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Input size")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=_constant)
        if type(data) is not dict or set(data) != {"handoff", "assumptions"} or type(data["handoff"]) is not str:
            raise ValueError("Input contract")
        secret = os.environ.get("BAKATA_COST_RETURN_KEY_HEX", "")
        if not re.fullmatch(r"[0-9a-f]{64}", secret):
            raise ValueError("Key unavailable")
        result = sign(data["handoff"].encode("utf-8"), data["assumptions"], now=int(time.time()), key=bytes.fromhex(secret))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(1, "Campaign result refused; review locally.\n")
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
