"""Offline normalizer for captured TikTok Discovery API responses.

The Discovery API (`/discovery/trending_list/`) is the free, authorized way
to read TikTok hashtag trends with a TikTok for Business advertiser account.
This adapter performs NO network access and stores NO credentials: the
caller passes an OPAQUE advertiser reference (the raw id stays in the Host
Agent), the access token never enters the payload, and only already
captured JSON is validated.

Ranks, views and posts are relative signals of the selected region and
window, not demand, sales or a census. A hashtag outside the top 200 is
"not observed", never zero; `rank_change` is TikTok's own sign convention
(positive = moved up, negative = moved down, "NEW" = absent from the
previous top 200), preserved verbatim and never interpreted as growth.
"""
import hashlib
import json
import re
from datetime import datetime

SCHEMA = "bakata-tiktok-discovery-evidence-v1"
SOURCE = "tiktok_discovery_api"
ENDPOINT_REF = "discovery/trending_list"
# Reviewed API versions only: an unreviewed version must not be normalized.
API_VERSIONS = ("v1.3",)
MAX_HASHTAGS = 200
MAX_HISTORY = 30

# Proposed cache TTL per declared window (policy, not a published SLA).
WINDOWS = {"1DAY": 3600, "7DAY": 21600, "30DAY": 43200, "120DAY": 86400}

_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_COUNTRY = re.compile(r"[A-Z]{2}")
_FILTER = re.compile(r"[A-Za-z0-9_]{1,64}")
_REQUEST = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_HASHTAG_ID = re.compile(r"[0-9]{1,32}")
_DIGITS = re.compile(r"[0-9]+")
_SIGNED = re.compile(r"-?[0-9]+")


def _captured(value):
    """Explicit UTC timestamp validated against the real calendar."""
    if not isinstance(value, str) or _UTC.fullmatch(value) is None:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("captured_at must be an explicit UTC timestamp") from None
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    return value


def _number(value, *, signed=False, nullable=False, minimum=0):
    """API numbers arrive as ints or digit strings; never accept bools/floats."""
    if value is None and nullable:
        return None
    if type(value) is int:
        number = value
    elif isinstance(value, str) and (signed and _SIGNED.fullmatch(value) or not signed and _DIGITS.fullmatch(value)):
        number = int(value)
    else:
        raise ValueError("Invalid API number")
    if number < minimum:
        raise ValueError("Invalid API number")
    return number


def _date(value, latest):
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError("Invalid history date")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("Invalid history date") from None
    if parsed.strftime("%Y-%m-%d") != value or value > latest:
        raise ValueError("Invalid history date")
    return value


def _text(value, maximum):
    if not isinstance(value, str):
        raise ValueError("Invalid API text")
    text = value.strip()
    if not 1 <= len(text) <= maximum or any(ord(char) < 32 for char in text):
        raise ValueError("Invalid API text")
    return text


def normalize_trending_list(payload, *, captured_at, api_version, advertiser_ref):
    """Normalize one captured `/discovery/trending_list/` response.

    ``advertiser_ref`` is an opaque reference to the authorized advertiser,
    never the raw id. Returns ``{"schema", "source", "endpoint_ref",
    "api_version", "captured_at", "advertiser_ref", "filters",
    "payload_sha256", "received", "status", "records"}``. ``status`` is "ok"
    or "empty"; an empty list is not zero activity. Duplicate hashtags are
    rejected as a source anomaly, never silently dropped.
    """
    captured = _captured(captured_at)
    if api_version not in API_VERSIONS:
        raise ValueError("Invalid API version")
    if not isinstance(advertiser_ref, str) or _REQUEST.fullmatch(advertiser_ref) is None:
        raise ValueError("Invalid advertiser reference")
    if not isinstance(payload, dict) or set(payload) != {"code", "message", "request_id", "data"}:
        raise ValueError("Unexpected Discovery envelope")
    if type(payload["code"]) is not int or payload["code"] != 0:
        raise ValueError("Discovery API error response")
    if not isinstance(payload["message"], str) or len(payload["message"]) > 200:
        raise ValueError("Unexpected Discovery envelope")
    if not isinstance(payload["request_id"], str) or _REQUEST.fullmatch(payload["request_id"]) is None:
        raise ValueError("Unexpected Discovery envelope")
    data = payload["data"]
    if not isinstance(data, dict) or set(data) != {"filter_info", "list"}:
        raise ValueError("Unexpected Discovery data")
    filters = data["filter_info"]
    if (not isinstance(filters, dict)
            or set(filters) != {"date_range", "country_code", "category_name", "industry_id"}
    ):
        raise ValueError("Unexpected Discovery filter info")
    if not isinstance(filters["date_range"], str) or filters["date_range"] not in WINDOWS:
        raise ValueError("Unknown date range")
    if not isinstance(filters["country_code"], str) or _COUNTRY.fullmatch(filters["country_code"]) is None:
        raise ValueError("Invalid country code")
    for key in ("category_name", "industry_id"):
        if not isinstance(filters[key], str) or _FILTER.fullmatch(filters[key]) is None:
            raise ValueError("Invalid filter info")
    hashtags = data["list"]
    if not isinstance(hashtags, list) or len(hashtags) > MAX_HASHTAGS:
        raise ValueError("Invalid hashtag list")

    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    payload_sha = hashlib.sha256(raw.encode("ascii")).hexdigest()
    captured_date = captured[:10]
    ttl = WINDOWS[filters["date_range"]]
    records = []
    seen = set()
    seen_ranks = set()
    for hashtag in hashtags:
        if not isinstance(hashtag, dict) or set(hashtag) != {
            "hashtag_id", "hashtag_name", "rank_position", "rank_change", "views",
            "posts", "views_global_lifetime", "posts_global_lifetime",
            "top_country_list", "trending_history",
        }:
            raise ValueError("Unexpected hashtag entry")
        hashtag_id = hashtag["hashtag_id"]
        if not isinstance(hashtag_id, str) or _HASHTAG_ID.fullmatch(hashtag_id) is None:
            raise ValueError("Invalid hashtag id")
        name = _text(hashtag["hashtag_name"], 200)
        rank = _number(hashtag["rank_position"], minimum=1)
        if rank > MAX_HASHTAGS or rank in seen_ranks:
            raise ValueError("Invalid rank sequence")
        seen_ranks.add(rank)
        rank_change = hashtag["rank_change"]
        if rank_change == "NEW":
            rank_change_value = "NEW"
        else:
            rank_change_value = _number(rank_change, signed=True, minimum=-MAX_HASHTAGS)
            if abs(rank_change_value) > MAX_HASHTAGS:
                raise ValueError("Invalid rank change")
        counts = {}
        for key in ("views", "posts", "views_global_lifetime", "posts_global_lifetime"):
            counts[key] = _number(hashtag[key])
        countries = hashtag["top_country_list"]
        if (not isinstance(countries, list) or len(countries) > 5
                or any(not isinstance(code, str) or _COUNTRY.fullmatch(code) is None for code in countries)
                or len(set(countries)) != len(countries)):
            raise ValueError("Invalid top country list")
        history = hashtag["trending_history"]
        if not isinstance(history, list) or len(history) > MAX_HISTORY:
            raise ValueError("Invalid trending history")
        history_out = []
        prior_date = None
        for entry in history:
            if not isinstance(entry, dict) or set(entry) != {"date", "rank_position_daily", "views_daily"}:
                raise ValueError("Unexpected history entry")
            entry_date = _date(entry["date"], captured_date)
            if prior_date is not None and entry_date <= prior_date:
                raise ValueError("History dates must be unique and ascending")
            prior_date = entry_date
            history_out.append({
                "date": entry_date,
                "rank_position_daily": _number(entry["rank_position_daily"], nullable=True, minimum=1),
                "views_daily": _number(entry["views_daily"], nullable=True),
            })
        canonical = "|".join([
            SOURCE, filters["country_code"], filters["date_range"],
            filters["category_name"], filters["industry_id"], hashtag_id,
            api_version, captured,
        ])
        dedupe = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        if dedupe in seen:
            # A repeated hashtag for the same snapshot is a source anomaly,
            # never silently dropped.
            raise ValueError("Duplicate hashtag entry")
        seen.add(dedupe)
        records.append({
            "schema": SCHEMA,
            "source": SOURCE,
            # Self-descriptive record: context travels with each row so a
            # record can never be compared across countries or windows by
            # accident.
            "country_code": filters["country_code"],
            "date_range": filters["date_range"],
            "category_name": filters["category_name"],
            "industry_id": filters["industry_id"],
            "api_version": api_version,
            "advertiser_ref": advertiser_ref,
            "hashtag_id": hashtag_id,
            "hashtag_name": name,
            "rank_position": rank,
            "rank_change": rank_change_value,
            "views": counts["views"],
            "posts": counts["posts"],
            "views_global_lifetime": counts["views_global_lifetime"],
            "posts_global_lifetime": counts["posts_global_lifetime"],
            "top_country_list": list(countries),
            "top_countries_observed": countries != [],
            "trending_history": history_out,
            "history_days": len(history_out),
            "captured_at": captured,
            "payload_sha256": payload_sha,
            "dedupe_key": dedupe,
            "ttl_seconds": ttl,
            # Region/window relative ranking, never demand or a census.
            "metric_type": "hashtag_rank",
            "history_is_partial": any(
                item["rank_position_daily"] is None or item["views_daily"] is None
                for item in history_out
            ),
        })
    return {
        "schema": SCHEMA,
        "source": SOURCE,
        "endpoint_ref": ENDPOINT_REF,
        "api_version": api_version,
        "captured_at": captured,
        "advertiser_ref": advertiser_ref,
        "filters": {
            "date_range": filters["date_range"],
            "country_code": filters["country_code"],
            "category_name": filters["category_name"],
            "industry_id": filters["industry_id"],
        },
        "payload_sha256": payload_sha,
        "received": len(hashtags),
        "status": "ok" if records else "empty",
        "records": records,
    }
