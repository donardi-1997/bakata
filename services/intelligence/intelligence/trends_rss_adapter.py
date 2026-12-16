"""Offline parser for the public Google Trends "Trending Now" RSS feed.

The feed is the only Google Trends access that is authorized today
(robots.txt does not block it and Google documents RSS/CSV exports). This
adapter performs NO network access: the operator/Host Agent fetches the raw
feed under an authorized operation and this module only validates and
normalizes the captured bytes into evidence records.

It is a conjunctural signal, not demand: the feed lists at most the ten
most recent trends per geo with coarse traffic buckets. An empty feed is
"empty", never zero demand, and a missing item is "not observed".
"""
import hashlib
import json
import re
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from xml.etree import ElementTree

SCHEMA = "bakata-trends-rss-evidence-v1"
SOURCE = "google_trends_rss"
SOURCE_URL = "https://trends.google.com/trending/rss?geo="
ACCESS_METHOD = "official_public_feed"
TTL_SECONDS = 3600
MAX_BYTES = 262144
MAX_ITEMS = 50
_GEO = re.compile(r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?")
_TRAFFIC = re.compile(r"[0-9][0-9.,]*\+?")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _captured(value):
    if not isinstance(value, str) or _UTC.fullmatch(value) is None:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("captured_at must be an explicit UTC timestamp") from None
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("captured_at must be an explicit UTC timestamp")
    return value


def _text(value, maximum):
    if not isinstance(value, str):
        raise ValueError("Invalid feed text")
    text = value.strip()
    if not 1 <= len(text) <= maximum:
        raise ValueError("Invalid feed text")
    if any(ord(char) < 32 for char in text):
        raise ValueError("Invalid feed text")
    return text


def parse(raw, *, geo, captured_at):
    """Parse one captured feed into evidence records.

    ``raw`` is the exact bytes/text captured from the feed URL, ``geo`` the
    requested country/region code and ``captured_at`` an explicit UTC
    timestamp (never read from the clock here). Returns
    ``{"schema", "geo", "captured_at", "source_url", "payload_sha256",
    "status", "records"}`` with ``status`` "ok" or "empty" (an empty feed
    is not zero demand).
    """
    if not isinstance(geo, str) or _GEO.fullmatch(geo) is None:
        raise ValueError("Invalid geo code")
    captured = _captured(captured_at)
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Feed is not UTF-8") from None
        payload = raw
    elif isinstance(raw, str):
        text = raw
        payload = raw.encode("utf-8")
    else:
        raise ValueError("Feed must be bytes or text")
    if not 0 < len(payload) <= MAX_BYTES:
        raise ValueError("Feed size out of bounds")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("Feed entity declarations are not accepted")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise ValueError("Feed is not valid XML") from None
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("Unexpected feed shape")

    payload_sha = hashlib.sha256(payload).hexdigest()
    source_url = SOURCE_URL + geo
    records = []
    seen = set()
    received = 0
    for item in channel.findall("item")[:MAX_ITEMS]:
        received += 1
        title_el = item.find("title")
        pub_el = item.find("pubDate")
        traffic_el = item.find("{https://trends.google.com/trending/rss}approx_traffic")
        if title_el is None or pub_el is None:
            raise ValueError("Feed item without title or publication date")
        title = _text(title_el.text or "", 300)
        try:
            published = parsedate_to_datetime((pub_el.text or "").strip())
        except (TypeError, ValueError):
            raise ValueError("Invalid item publication date") from None
        if published is None or published.tzinfo is None:
            raise ValueError("Invalid item publication date")
        published_at = published.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if published_at > captured:
            raise ValueError("Item published after the capture")
        traffic = None
        if traffic_el is not None and (traffic_el.text or "").strip():
            traffic = traffic_el.text.strip()
            if _TRAFFIC.fullmatch(traffic) is None:
                raise ValueError("Invalid traffic bucket")
        canonical = json.dumps(
            [SOURCE, geo, title, published_at, traffic],
            separators=(",", ":"), ensure_ascii=True,
        )
        dedupe = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        if dedupe in seen:
            continue
        seen.add(dedupe)
        records.append({
            "schema": SCHEMA,
            "source": SOURCE,
            "access_method": ACCESS_METHOD,
            "geo": geo,
            "title": title,
            "approx_traffic_bucket": traffic,
            "published_at": published_at,
            "source_url": source_url,
            "captured_at": captured,
            "payload_sha256": payload_sha,
            "dedupe_key": dedupe,
            "ttl_seconds": TTL_SECONDS,
            # Relative interest in one request is never absolute volume.
            "metric_type": "approx_traffic_bucket",
        })
    return {
        "schema": SCHEMA,
        "geo": geo,
        "captured_at": captured,
        "source_url": source_url,
        "payload_sha256": payload_sha,
        "received": received,
        "deduplicated": received - len(records),
        "status": "ok" if records else "empty",
        "records": records,
    }
