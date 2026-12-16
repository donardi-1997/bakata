"""Offline media-reference capture for the Dropi detail adapter (contract v3).

Only references are handled here: no image bytes, no network client and no
credentials. The detail envelope is already modelled by the adapter, so tests
drive this module with a simulated transport. api.dropi.co references are
archived but never downloaded; only the CDN is a download candidate.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from urllib.parse import quote, unquote, urlsplit

CDN_HOST = "d39ru7awumhhs2.cloudfront.net"
API_HOST = "api.dropi.co"
HOSTS = {CDN_HOST: "dropi-cdn", API_HOST: "dropi-api"}

REFERENCE_SCHEMA = "bakata-media-reference-v1"
CAMPAIGN_SCHEMA = "bakata-media-campaign-v1"

MAX_REFERENCES = 20
MAX_DOWNLOADABLE = 8
MAX_URL_BYTES = 1024
MAX_REFERENCE_BYTES = 32 * 1024
MAX_DETAIL_BYTES = 48 * 1024
MAX_WINDOW_BYTES = 1024 * 1024
DETAIL_RESPONSE_LIMIT = 512 * 1024
MAX_DETAILS_PER_WINDOW = 10
DETAIL_ENDPOINT = "https://api.dropi.co/integrations/products/v2/"

SOURCES = ("gallery", "photos")
ROLES = ("primary", "additional")
STATES = ("pendiente", "reservado", "disponible", "no_disponible", "obsoleto", "error_transitorio")
TRUNCATION_REASONS = ("reference_cap", "byte_budget", "download_cap", "source_cut")

COUNTERS = (
    "accepted_refs", "rejected_query", "rejected_fragment", "rejected_scheme",
    "rejected_host", "rejected_userinfo", "rejected_port", "rejected_path",
    "missing_url", "urls3_invalid_fallback_url", "urls3_invalid_dropped",
    "duplicate_refs", "hash_mismatch", "hash_collision", "over_reference_cap",
    "over_byte_budget", "over_download_cap", "detail_error", "reused_receipt",
)

EXTERNAL_ID = re.compile(r"[1-9][0-9]{0,29}")
SUPPLIER = re.compile(r"[1-9][0-9]{0,9}")
SHA256 = re.compile(r"[a-f0-9]{64}")


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def campaign_id(approval_ref: str, mode: str, supplier_store_id: str) -> str:
    if not isinstance(approval_ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", approval_ref):
        raise ValueError("campaign identity")
    if mode not in ("initial", "maintenance"):
        raise ValueError("campaign identity")
    if not isinstance(supplier_store_id, str) or not SUPPLIER.fullmatch(supplier_store_id):
        raise ValueError("campaign identity")
    return sha256_hex(canonical_json([CAMPAIGN_SCHEMA, approval_ref, mode, supplier_store_id]))


def request_digest(campaign: str, identity: str, external_id: str) -> str:
    for value in (campaign, identity):
        if not isinstance(value, str) or not SHA256.fullmatch(value):
            raise ValueError("request identity")
    if not isinstance(external_id, str) or not EXTERNAL_ID.fullmatch(external_id):
        raise ValueError("request identity")
    return sha256_hex(canonical_json(
        [campaign, identity, external_id, DETAIL_ENDPOINT + external_id, "GET"]))


def refs_digest(entries) -> str:
    hashes = []
    for entry in entries:
        value = entry.get("url_sha256") if isinstance(entry, dict) else None
        if not isinstance(value, str) or not SHA256.fullmatch(value):
            raise ValueError("reference hash")
        hashes.append(value)
    return sha256_hex(canonical_json(hashes))


def detail_digest(state: str, truncated: bool, truncation_reason, entries) -> str:
    if state not in STATES or type(truncated) is not bool:
        raise ValueError("detail digest")
    if (truncation_reason is not None and truncation_reason not in TRUNCATION_REASONS) \
            or (truncated and truncation_reason is None) or (not truncated and truncation_reason is not None):
        raise ValueError("detail digest")
    projected = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("detail digest")
        projected.append({"url_sha256": entry.get("url_sha256"), "host": entry.get("host"),
                          "source": entry.get("source"), "position": entry.get("position"),
                          "role": entry.get("role")})
    return sha256_hex(canonical_json({"state": state, "truncated": truncated,
                                     "truncation_reason": truncation_reason, "entries": projected}))


def empty_counters() -> dict:
    return {name: 0 for name in COUNTERS}


RECEIPT_TTL_SECONDS = 24 * 60 * 60
RECEIPT_MAX_ENTRIES = 256
RECEIPT_MAX_BYTES = 1024 * 1024
RECEIPT_FIELDS = {"identity", "supplier_store_id", "detail_id", "observed_at",
                  "response_sha256", "refs_sha256", "reuse_until"}


class DetailReceiptCache:
    """Bounded in-memory detail receipts, keyed per (supplier, detail id).

    A receipt never stores raw bodies or URLs. TTL is per receipt and never
    longer than 24 h; the LRU is bounded by entries and bytes.
    """

    def __init__(self, *, max_entries: int = RECEIPT_MAX_ENTRIES,
                 max_bytes: int = RECEIPT_MAX_BYTES, ttl: int = RECEIPT_TTL_SECONDS):
        if type(max_entries) is not int or max_entries < 1 \
                or type(max_bytes) is not int or max_bytes < 1 \
                or type(ttl) is not int or not 0 < ttl <= RECEIPT_TTL_SECONDS:
            raise ValueError("receipt cache bounds")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl = ttl
        self._entries = OrderedDict()
        self._bytes = 0

    @staticmethod
    def _key(supplier_store_id, detail_id):
        if not isinstance(supplier_store_id, str) or not SUPPLIER.fullmatch(supplier_store_id):
            raise ValueError("receipt key")
        if not isinstance(detail_id, str) or not EXTERNAL_ID.fullmatch(detail_id):
            raise ValueError("receipt key")
        return supplier_store_id, detail_id

    def put(self, receipt, *, now: int) -> None:
        if type(now) is not int or not isinstance(receipt, dict) or set(receipt) != RECEIPT_FIELDS:
            raise ValueError("receipt fields")
        identity = receipt["identity"]
        if not isinstance(identity, str) or not SHA256.fullmatch(identity):
            raise ValueError("receipt identity")
        for name in ("response_sha256", "refs_sha256"):
            if not isinstance(receipt[name], str) or not SHA256.fullmatch(receipt[name]):
                raise ValueError("receipt digest")
        if type(receipt["observed_at"]) is not int or type(receipt["reuse_until"]) is not int:
            raise ValueError("receipt time")
        if not now < receipt["reuse_until"] <= now + self.ttl:
            raise ValueError("receipt expiry")
        key = self._key(receipt["supplier_store_id"], receipt["detail_id"])
        size = len(canonical_json(receipt).encode("utf-8"))
        if size > self.max_bytes:
            raise ValueError("receipt too large")
        if key in self._entries:
            self._bytes -= self._entries[key][1]
            del self._entries[key]
        self._entries[key] = (dict(receipt), size)
        self._bytes += size
        while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
            _, (_, removed) = self._entries.popitem(last=False)
            self._bytes -= removed

    def get(self, supplier_store_id, detail_id, *, now: int):
        if type(now) is not int:
            raise ValueError("receipt time")
        key = self._key(supplier_store_id, detail_id)
        entry = self._entries.get(key)
        if entry is None:
            return None
        if now >= entry[0]["reuse_until"]:
            self._bytes -= entry[1]
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return dict(entry[0])


def _reject(reason: str):
    return None, reason


def _canonicalize_once(raw, field: str):
    if field not in ("urlS3", "url"):
        raise ValueError("source field")
    host = CDN_HOST if field == "urlS3" else API_HOST
    if not isinstance(raw, str) or raw == "":
        return _reject("missing_url")
    if len(raw.encode("utf-8")) > MAX_URL_BYTES:
        return _reject("rejected_path")
    if raw.startswith("//") or raw.lower().startswith("http://"):
        return _reject("rejected_scheme")
    if not raw.startswith("https://"):
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", raw):
            return _reject("rejected_scheme")
        raw = "https://" + host + "/" + raw.lstrip("/")
    try:
        parts = urlsplit(raw)
    except ValueError:
        return _reject("rejected_path")
    if parts.scheme != "https":
        return _reject("rejected_scheme")
    try:
        port = parts.port
    except ValueError:
        return _reject("rejected_port")
    if parts.username is not None or parts.password is not None:
        return _reject("rejected_userinfo")
    if port is not None:
        return _reject("rejected_port")
    if parts.query:
        return _reject("rejected_query")
    if parts.fragment:
        return _reject("rejected_fragment")
    if parts.hostname != host:
        return _reject("rejected_host")
    path = parts.path
    if not path.startswith("/") or path == "/":
        return _reject("rejected_path")
    encoded = []
    for segment in path[1:].split("/"):
        if segment == "":
            return _reject("rejected_path")
        try:
            decoded = unquote(segment, errors="strict")
        except UnicodeDecodeError:
            return _reject("rejected_path")
        if decoded in ("", ".", "..") or re.search(r"[/\\?#:\x00-\x20\x7f]", decoded):
            return _reject("rejected_path")
        encoded.append(quote(decoded, safe=""))
    url = "https://" + host + "/" + "/".join(encoded)
    if len(url.encode("utf-8")) > MAX_URL_BYTES:
        return _reject("rejected_path")
    if any(not 0x21 <= ord(char) <= 0x7e for char in url):
        return _reject("rejected_path")
    if "%00" in url.lower() or re.search(r"%25(?:2f|5c)", url, re.IGNORECASE):
        return _reject("rejected_path")
    return url, None


def canonicalize(raw, field: str):
    """Returns (canonical_url, None) or (None, rejection_reason).

    Mirrors the audited DropifyDraftImport::imageReferences normalization:
    https only, exact allowlisted host, no credentials/port/query/fragment,
    decoded segments re-encoded once, no empty/./.. segments. Idempotence is
    checked explicitly.
    """
    url, reason = _canonicalize_once(raw, field)
    if url is None:
        return None, reason
    again, _ = _canonicalize_once(url, field)
    if again != url:
        return None, "rejected_path"
    return url, None


def _failure(counters: dict, code: str) -> dict:
    counters["detail_error"] += 1
    return {"schema": REFERENCE_SCHEMA, "state": "error_transitorio", "parked": True,
            "error": code, "entries": [], "counters": counters, "truncated": False,
            "truncation_reason": None, "bytes": 0, "downloadable": [], "refs_digest": None}


def window_total(results) -> int:
    total = 0
    for result in results:
        if not isinstance(result, dict) or type(result.get("bytes")) is not int or result["bytes"] < 0:
            raise ValueError("window result")
        total += result["bytes"]
    if total > MAX_WINDOW_BYTES:
        raise ValueError("STOP-MEDIA-CAPACITY")
    return total


def detail_references(detail, *, supplier_store_id: str, external_id: str) -> dict:
    """Extracts, canonicalizes, dedupes and caps references from a modelled detail."""
    if not isinstance(supplier_store_id, str) or not SUPPLIER.fullmatch(supplier_store_id):
        raise ValueError("supplier store")
    if not isinstance(external_id, str) or not EXTERNAL_ID.fullmatch(external_id):
        raise ValueError("external id")
    counters = empty_counters()
    if not isinstance(detail, dict) or detail.get("isSuccess") is not True:
        return _failure(counters, "STOP-DETAIL-PARTIAL")
    objects = detail.get("objects")
    if not isinstance(objects, dict):
        return _failure(counters, "STOP-DETAIL-PARTIAL")
    if "id" in objects and str(objects["id"]) != external_id:
        return _failure(counters, "STOP-DETAIL-PARTIAL")
    for field in SOURCES:
        value = objects.get(field, [])
        if value is None:
            continue
        if not isinstance(value, list):
            return _failure(counters, "STOP-MEDIA-SHAPE")

    accepted = []
    seen = {}
    truncation = set()
    bytes_total = 0

    def accept(url: str, host: str, source: str) -> None:
        nonlocal bytes_total
        digest = sha256_hex(url)
        if digest in seen:
            if seen[digest] == url:
                counters["duplicate_refs"] += 1
            else:
                counters["hash_collision"] += 1
            return
        seen[digest] = url
        if len(accepted) >= MAX_REFERENCES:
            counters["over_reference_cap"] += 1
            truncation.add("reference_cap")
            return
        if bytes_total + len(url.encode("utf-8")) > MAX_REFERENCE_BYTES:
            counters["over_byte_budget"] += 1
            truncation.add("byte_budget")
            return
        accepted.append({"position": len(accepted), "url": url, "url_sha256": digest,
                         "host": host, "source": source, "role": "additional"})
        bytes_total += len(url.encode("utf-8"))

    for source in SOURCES:
        photos = objects.get(source, [])
        if photos is None:
            continue
        for photo in photos:
            if not isinstance(photo, dict):
                counters["missing_url"] += 1
                continue
            raw_s3 = photo.get("urlS3")
            raw_url = photo.get("url")
            s3_reason = None
            if isinstance(raw_s3, str) and raw_s3 != "":
                url, s3_reason = canonicalize(raw_s3, "urlS3")
                if url is not None:
                    accept(url, "dropi-cdn", source)
                    continue
            if isinstance(raw_url, str) and raw_url != "":
                url, reason = canonicalize(raw_url, "url")
                if url is not None:
                    if s3_reason is not None:
                        counters["urls3_invalid_fallback_url"] += 1
                    accept(url, "dropi-api", source)
                    continue
                counters[reason] += 1
                if s3_reason is not None:
                    counters["urls3_invalid_dropped"] += 1
            else:
                if s3_reason is not None:
                    counters[s3_reason] += 1
                    counters["urls3_invalid_dropped"] += 1
                else:
                    counters["missing_url"] += 1

    primary = next((entry for entry in accepted if entry["host"] == "dropi-cdn"), None)
    if primary is not None:
        primary["role"] = "primary"
    downloadable = [entry["position"] for entry in accepted if entry["host"] == "dropi-cdn"]
    if len(downloadable) > MAX_DOWNLOADABLE:
        counters["over_download_cap"] += len(downloadable) - MAX_DOWNLOADABLE
        truncation.add("download_cap")
        downloadable = downloadable[:MAX_DOWNLOADABLE]
    while accepted and len(canonical_json(accepted).encode("utf-8")) > MAX_DETAIL_BYTES:
        accepted.pop()
        counters["over_byte_budget"] += 1
        truncation.add("byte_budget")
    bytes_total = sum(len(entry["url"].encode("utf-8")) for entry in accepted)
    counters["accepted_refs"] = len(accepted)
    reason = next((name for name in TRUNCATION_REASONS if name in truncation), None)
    return {"schema": REFERENCE_SCHEMA, "external_id": external_id,
            "supplier_store_id": supplier_store_id,
            "state": "disponible" if accepted else "no_disponible",
            "parked": False, "error": None, "entries": accepted, "counters": counters,
            "truncated": reason is not None, "truncation_reason": reason,
            "bytes": bytes_total, "downloadable": downloadable,
            "refs_digest": refs_digest(accepted)}


def decode_detail(raw, *, supplier_store_id: str, external_id: str) -> dict:
    """Size gate before parsing: an oversized detail is refused without partial parsing."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("detail body")
    counters = empty_counters()
    if len(raw) > DETAIL_RESPONSE_LIMIT:
        return _failure(counters, "STOP-DETAIL-PARTIAL")
    try:
        detail = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _failure(counters, "STOP-DETAIL-PARTIAL")
    return detail_references(detail, supplier_store_id=supplier_store_id, external_id=external_id)


def plan_details(products, *, details_per_window: int) -> dict:
    """One detail per (supplier, external id); duplicates are reused, never re-called."""
    if type(details_per_window) is not int or not 0 <= details_per_window <= MAX_DETAILS_PER_WINDOW:
        raise ValueError("details per window")
    counters = {"products_admitted": 0, "calls": 0, "reused": 0, "failed": 0,
                "rejected": 0, "deferred": 0}
    admitted = []
    seen = set()
    for item in products:
        if not isinstance(item, dict):
            counters["rejected"] += 1
            continue
        identity = item.get("identity")
        supplier = item.get("supplier_store_id")
        external = item.get("external_id")
        if not isinstance(identity, str) or not SHA256.fullmatch(identity) \
                or not isinstance(supplier, str) or not SUPPLIER.fullmatch(supplier):
            counters["rejected"] += 1
            continue
        if not isinstance(external, str) or not EXTERNAL_ID.fullmatch(external):
            counters["rejected"] += 1
            continue
        key = (supplier, external)
        if key in seen:
            counters["reused"] += 1
            continue
        seen.add(key)
        if len(admitted) >= details_per_window:
            counters["deferred"] += 1
            continue
        admitted.append({"identity": identity, "supplier_store_id": supplier,
                         "external_id": external})
    counters["products_admitted"] = len(admitted)
    counters["calls"] = len(admitted)
    return {"schema": "bakata-media-detail-plan-v1", "details": admitted, "counters": counters}


def capture_details(products, fetch, *, details_per_window: int, known=None) -> dict:
    """Calls the injected (simulated) transport at most once per planned product.

    `known` is the caller's durable idempotency check (for example an existing
    campaign receipt): known products are counted as reused and never fetched.
    """
    products = list(products)
    reused = 0
    if known is not None:
        remaining = []
        for item in products:
            if known(item):
                reused += 1
            else:
                remaining.append(item)
        products = remaining
    plan = plan_details(products, details_per_window=details_per_window)
    plan["counters"]["reused"] += reused
    plan["counters"]["products_admitted"] += reused
    results = []
    for item in plan["details"]:
        try:
            detail = fetch(item)
        except Exception as error:  # no retry: one documented attempt per product
            plan["counters"]["failed"] += 1
            results.append({"external_id": item["external_id"], "state": "failed",
                            "error": type(error).__name__})
            continue
        results.append({"external_id": item["external_id"], "state": "captured",
                        "detail": detail})
    return {"plan": plan, "results": results}
