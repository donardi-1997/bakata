"""Read a manually prepared catalog-bound Trend Radar packet; local offline output."""
import hashlib
import json
import re
import sys
from datetime import datetime
from .demand_trends import fields, unique_object
from .international_ad_signal import report

MAX_INPUT = 512 * 1024
HEX = re.compile(r"[0-9a-f]{64}")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")


def evaluate(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_INPUT:
        raise ValueError("Packet size")
    packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    fields(packet, ("schema", "observation", "evidence", "commercial_authorized", "dispatch_authorized"))
    if (packet["schema"] != "bakata-trend-radar-packet-v1"
            or packet["commercial_authorized"] is not False or packet["dispatch_authorized"] is not False):
        raise ValueError("Scope")
    obs = packet["observation"]
    fields(obs, ("identity", "observed_at", "digest"))
    for key in ("identity", "digest"):
        if not isinstance(obs[key], str) or not HEX.fullmatch(obs[key]):
            raise ValueError("Observation reference")
    stamp = obs["observed_at"]
    if not isinstance(stamp, str) or not STAMP.fullmatch(stamp):
        raise ValueError("Observation date")
    at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    evidence = packet["evidence"]
    fields(evidence, ("product_ref", "as_of", "markets", "local_sellers"))
    if evidence["product_ref"] != obs["identity"] or not isinstance(evidence["as_of"], str) or at.date().isoformat() > evidence["as_of"]:
        raise ValueError("Product binding")
    result = report(evidence)
    return {"schema":"bakata-trend-radar-evaluation-v1", "packet_sha256":hashlib.sha256(raw).hexdigest(),
            "observation":obs, "result":result, "live_observation_verified":False,
            "evidence_authenticated":False, "commercial_authorized":False, "dispatch_authorized":False}


def main():
    try:
        value = evaluate(sys.stdin.buffer.read(MAX_INPUT+1))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print("Trend Radar: paquete inválido; revisar evidencia local.", file=sys.stderr)
        return 1
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
