"""Offline normalizer for captured TikTok Discovery API responses.

The Discovery API (`/discovery/trending_list/`) is the free, authorized way
to read TikTok hashtag trends with a TikTok for Business advertiser account.
This adapter performs NO network access and stores NO credentials: the
advertiser id is hashed, the access token never enters the payload, and only
already captured JSON is validated.

Ranks and views are relative signals of the selected region and window, not
demand, sales or a census: a hashtag outside the top 200 is "not observed",
never zero.
"""
import hashlib
import json
import re

SCHEMA = "bakata-tiktok-discovery-evidence-v1"
SOURCE = "tiktok_discovery_api"
ENDPOINT_REF = "discovery/trending_list"
API_VERSION_PATTERN = re.compile(r"v[0-9]\.[0-9]")
MAX_HASHTAGS = 200
MAX_HISTORY = 30

# Proposed cache TTL per declared window (policy, not a published SLA).
WINDOWS = {"1DAY": 3600, "7DAY": 21600, "30DAY": 43200, "120DAY": 86400}

_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_COUNTRY = re.compile(r"[A-Z]{2}")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DIGITS = re.compile(r"[0-9]+")
_SIGNED = re.compile(r"-?[0-9]+")


def _captured(value):
    if not isinstance(value, str) or _UTC.fullmatch(value) is None:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    return value


def _number(value, *, signed=False, nullable=False):
    """API numbers arrive as ints or digit strings; never accept bools/floats."""
    if value is None and nullable:
        return None
    if type(value) is int:
        number = value
    elif isinstance(value, str) and (signed and _SIGNED.fullmatch(value) or not signed and _DIGITS.fullmatch(value)):
        number = int(value)
    else:
        raise ValueError("Invalid API number")
    if number < 0 and not signed:
        raise ValueError("Invalid API number")
    return number


def _date(value, latest):
    if not isinstance(value, str):
        raise ValueError("Invalid history date")
    match = _DATE.fullmatch(value)
    if match is None:
        raise ValueError("Invalid history date")
    year, month, day = (int(part) for part in match.groups())
    if month < 1 or month > 12 or day < 1 or day > 31 or value > latest:
        raise ValueError("Invalid history date")
    return value


def _advertiser_ref(advertiser_id):
    if type(advertiser_id) is not int or advertiser_id < 1:
        raise ValueError("Invalid advertiser id")
    # The raw advertiser id never leaves this function.
    return hashlib.sha256(("tiktok-advertiser:" + str(advertiser_id)).encode("ascii")).hexdigest()


def normalize_trending_list(payload, *, captured_at, api_version, advertiser_id):
    """Normalize one captured `/discovery/trending_list/` response.

    Returns ``{"schema", "source", "endpoint_ref", "api_version",
    "captured_at", "advertiser_ref", "filters", "payload_sha256", "status",
    "records"}``. ``status`` is "ok" or "empty"; an empty list is not a
    statement of zero activity.
    """
    captured = _captured(captured_at)
    if not isinstance(api_version, str) or API_VERSION_PATTERN.fullmatch(api_version) is None:
        raise ValueError("Invalid API version")
    if not isinstance(payload, dict) or set(payload) != {"code", "message", "request_id", "data"}:
        raise ValueError("Unexpected Discovery envelope")
    if type(payload["code"]) is not int or payload["code"] != 0:
        raise ValueError("Discovery API error response")
    if not isinstance(payload["message"], str) or not isinstance(payload["request_id"], str) or payload["request_id"] == "":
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
        if not isinstance(filters[key], str) or filters[key] == "":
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
    for hashtag in hashtags:
        if not isinstance(hashtag, dict) or set(hashtag) != {
            "hashtag_id", "hashtag_name", "rank_position", "rank_change", "views",
            "posts", "views_global_lifetime", "posts_global_lifetime",
            "top_country_list", "trending_history",
        }:
            raise ValueError("Unexpected hashtag entry")
        hashtag_id = hashtag["hashtag_id"]
        if not isinstance(hashtag_id, str) or _DIGITS.fullmatch(hashtag_id) is None:
            raise ValueError("Invalid hashtag id")
        name = hashtag["hashtag_name"]
        if not isinstance(name, str) or not 1 <= len(name) <= 200:
            raise ValueError("Invalid hashtag name")
        rank = _number(hashtag["rank_position"])
        if rank < 1:
            raise ValueError("Invalid rank position")
        rank_change = hashtag["rank_change"]
        if rank_change == "NEW":
            rank_change_value = "NEW"
        else:
            rank_change_value = _number(rank_change, signed=True)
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
        for entry in history:
            if not isinstance(entry, dict) or set(entry) != {"date", "rank_position_daily", "views_daily"}:
                raise ValueError("Unexpected history entry")
            history_out.append({
                "date": _date(entry["date"], captured_date),
                "rank_position_daily": _number(entry["rank_position_daily"], nullable=True),
                "views_daily": _number(entry["views_daily"], nullable=True),
            })
        canonical = "|".join([
            SOURCE, filters["country_code"], filters["date_range"],
            filters["category_name"], hashtag_id, captured_date,
        ])
        dedupe = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        if dedupe in seen:
            continue
        seen.add(dedupe)
        records.append({
            "schema": SCHEMA,
            "source": SOURCE,
            "hashtag_id": hashtag_id,
            "hashtag_name": name,
            "rank_position": rank,
            "rank_change": rank_change_value,
            "views": counts["views"],
            "posts": counts["posts"],
            "views_global_lifetime": counts["views_global_lifetime"],
            "posts_global_lifetime": counts["posts_global_lifetime"],
            "top_country_list": countries,
            "trending_history": history_out,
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
        "advertiser_ref": _advertiser_ref(advertiser_id),
        "filters": {
            "date_range": filters["date_range"],
            "country_code": filters["country_code"],
            "category_name": filters["category_name"],
            "industry_id": filters["industry_id"],
        },
        "payload_sha256": payload_sha,
        "status": "ok" if records else "empty",
        "records": records,
    }
