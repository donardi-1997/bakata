"""Offline campaign identity and UTM manifest; no tracking or ad activation."""
import copy
from datetime import datetime, timedelta
import hashlib
import json
import re
import sys
from urllib.parse import urlencode

from .references import ref

VERSION = "marketing-attribution-v1"
MAX_INPUT = 65536
CHANNELS = {"meta": "paid_social", "tiktok": "paid_social", "google": "paid_search"}
FIELDS = {"version", "product_ref", "experiment_ref", "review_ref", "platform",
          "attribution", "start_utc", "end_utc", "destination", "campaigns"}


def _record(value, fields):
    if type(value) is not dict or set(value) != fields:
        raise ValueError("Unexpected manifest fields")


def _utc(value):
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("Expected exact UTC timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def _destination(value):
    # A narrow canonical URL grammar, not a generic URL sanitizer. Reject even
    # empty query/fragment delimiters, escaping, alternate hosts and ports.
    if type(value) is not str or not re.fullmatch(
            r"https://bakata\.store/(?:product|producto)/[a-z0-9][a-z0-9_-]{0,127}/?", value):
        raise ValueError("Unreviewed destination shape")
    return value


def _bounded_list(value, maximum):
    if type(value) is not list or not 1 <= len(value) <= maximum:
        raise ValueError("Invalid collection size")


def report(data):
    """Validate a single-platform manifest and derive unique local UTM links."""
    _record(data, FIELDS)
    if data["version"] != VERSION:
        raise ValueError("Unsupported manifest version")
    for key in ("product_ref", "experiment_ref", "review_ref"):
        ref(data[key])
    platform = data["platform"]
    if type(platform) is not str or platform not in CHANNELS:
        raise ValueError("Unsupported channel")
    attribution = data["attribution"]
    _record(attribution, {"model", "window_days"})
    days = attribution["window_days"]
    if attribution["model"] != "last-paid-click" or type(days) is not int or not 1 <= days <= 30:
        raise ValueError("Unsupported attribution policy")
    start, end = _utc(data["start_utc"]), _utc(data["end_utc"])
    if not timedelta(0) < end - start <= timedelta(days=90):
        raise ValueError("Invalid experiment window")
    destination = _destination(data["destination"])
    campaigns = data["campaigns"]
    _bounded_list(campaigns, 20)
    seen_campaigns = set()
    links = []
    for campaign in campaigns:
        _record(campaign, {"campaign_ref", "variants"})
        campaign_ref = ref(campaign["campaign_ref"])
        if campaign_ref in seen_campaigns:
            raise ValueError("Duplicate campaign")
        seen_campaigns.add(campaign_ref)
        variants = campaign["variants"]
        _bounded_list(variants, 10)
        seen_variants = set()
        for variant in variants:
            variant_ref = ref(variant)
            if variant_ref in seen_variants:
                raise ValueError("Duplicate variant")
            seen_variants.add(variant_ref)
            # '~' cannot occur in a validated opaque reference, so composition
            # is unambiguous even when the references themselves contain dots.
            query = urlencode([
                ("utm_source", platform), ("utm_medium", CHANNELS[platform]),
                ("utm_campaign", data["experiment_ref"] + "~" + campaign_ref),
                ("utm_content", variant_ref),
            ])
            links.append({"campaign_ref": campaign_ref, "variant_ref": variant_ref,
                          "url": destination + "?" + query})
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(canonical) > MAX_INPUT:
        raise ValueError("Manifest too large")
    return {"version": VERSION, "manifest": copy.deepcopy(data),
            "manifest_sha256": hashlib.sha256(canonical).hexdigest(), "links": links,
            "spend_authorized": False, "campaign_activated": False,
            "tracking_enabled": False, "woo_mutation": False}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("Invalid JSON constant")


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError("Manifest too large")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
        result = report(data)
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    except (ValueError, RecursionError, TypeError, OverflowError):
        print("Invalid marketing attribution manifest", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
