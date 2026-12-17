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
import time
from collections import OrderedDict
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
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
# Local execution-slice protection (contract v3.4 C-3, A3 review): the
# item bound is *derived* from local resources, never a capture quota and
# never the census budget. Per item we reserve the worst-case detail
# envelope (MAX_DETAIL_BYTES) plus fixed local overhead; the slice must
# fit both the 1 MiB window reserve and the caller-supplied slice memory
# budget (from the host MemAvailable guard), under a technical ceiling.
ITEM_OVERHEAD_BYTES = 32 * 1024
LOCAL_SLICE_TECHNICAL_CEILING = 256
MAX_DETAILS_PER_SLICE = LOCAL_SLICE_TECHNICAL_CEILING
DETAIL_ENDPOINT = "https://api.dropi.co/integrations/products/v2/"

# Provider header numeric ranges (C-5): values outside these are malformed
# and ignored entirely (never used to widen anything). Reset semantics are
# *delta-seconds*, assumed and versioned: confirming the real provider
# semantics is pilot evidence, and changing it requires a contract version.
PROVIDER_COUNT_MAX = 10 ** 12
PROVIDER_RESET_MAX_SECONDS = 31 * 86400
PROVIDER_RETRY_AFTER_MAX_SECONDS = 31 * 86400
PROVIDER_RESET_SEMANTICS = "delta_seconds_v1_requires_pilot_evidence"
_EPOCH_MAX = 4102444800  # 2100-01-01, mirrors the regulator bound


def derive_slice_bound(*, slice_memory_budget_bytes=None) -> int:
    """Maximum items per execution slice from local resources only.

    ``slice_memory_budget_bytes`` is the slice's share of host-available
    memory supplied by the caller's 4 GB guard; ``None`` derives the bound
    from the window reserve alone. The result is a protection ceiling:
    asking for more items, or a slice above the derived bound, fails closed
    in ``plan_details`` rather than silently truncating.
    """
    per_item = MAX_DETAIL_BYTES + ITEM_OVERHEAD_BYTES
    bound = min(LOCAL_SLICE_TECHNICAL_CEILING, MAX_WINDOW_BYTES // per_item)
    if slice_memory_budget_bytes is not None:
        if type(slice_memory_budget_bytes) is not int \
                or slice_memory_budget_bytes < 0:
            raise ValueError("slice memory budget")
        bound = min(bound, slice_memory_budget_bytes // per_item)
    return bound

GLOBAL_STOP_CODES = frozenset({
    "STOP-AUTH-401", "STOP-AUTH-403", "STOP-AUTH-REVOKED", "STOP-AUTH-EXPIRED",
    "STOP-AUTH-SEQUENCE", "STOP-AUTH-SIGNATURE", "STOP-MEDIA-CAPACITY",
    "STOP-PRIORITY-BINDING", "STOP-PROVIDER-RESTRICTION",
    "STOP-REGULATOR-CLOCK", "STOP-CHECKPOINT-STALE",
    "STOP-SCOPE-CHECKPOINT-MISMATCH", "STOP-SCOPE-DIGEST",
    "STOP-POPULATION-LEDGER", "STOP-POPULATION-CONFLICT",
    # Grant-level failures (#799 residual): every later identity would
    # fail the same signed-envelope check, so the burst stops instead of
    # parking each identity in turn -- notably STOP-AUTH-SCOPE from
    # identity_in_scope, which previously never stopped the burst.
    "STOP-AUTH-SCHEMA", "STOP-AUTH-SUPERSEDED", "STOP-AUTH-NOT-YET-VALID",
    "STOP-AUTH-RELEASE", "STOP-AUTH-CONTRACT", "STOP-AUTH-SCOPE",
    "STOP-AUTH-EXECUTOR",
})


class SimulatedResponse:
    """Injected transport result for offline wiring tests.

    ``body`` is the modelled detail (dict) or raw bytes/str. A plain dict
    returned by a legacy simulated fetch is treated as a 200 detail.
    """

    def __init__(self, status: int, headers=None, body=None):
        self.status = status
        self.headers = headers
        self.body = body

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
    """Accounted window bytes: payload bytes plus per-item local overhead."""
    total = 0
    for result in results:
        if not isinstance(result, dict) or type(result.get("bytes")) is not int or result["bytes"] < 0:
            raise ValueError("window result")
        total += result["bytes"] + ITEM_OVERHEAD_BYTES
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


def plan_details(products, *, slice_size: int | None = None,
                 details_per_window: int | None = None,
                 slice_memory_budget_bytes: int | None = None) -> dict:
    """One detail per (supplier, external id); duplicates are reused, never re-called.

    ``slice_size`` is a local execution-slice bound, not a request quota;
    when omitted it is the bound derived by ``derive_slice_bound`` from
    local resources. ``details_per_window`` is accepted as the historical
    alias only. A slice above the derived local bound fails closed.
    """
    bound = derive_slice_bound(
        slice_memory_budget_bytes=slice_memory_budget_bytes)
    if slice_size is None:
        slice_size = details_per_window
    if slice_size is None:
        slice_size = bound
    if type(slice_size) is not int or not 0 <= slice_size <= bound:
        raise ValueError("details per window")
    details_per_window = slice_size
    counters = {"products_admitted": 0, "calls": 0, "reused": 0, "failed": 0,
                "rejected": 0, "deferred": 0, "parked": 0, "wait": 0}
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
    return {"schema": "bakata-media-detail-plan-v1", "details": admitted,
            "counters": counters, "slice_bound": bound,
            "slice_size": slice_size}


_HEADER_FIELDS = {
    "limit": (("ratelimit-limit", "x-ratelimit-limit"), "RateLimit-Limit"),
    "remaining": (("ratelimit-remaining", "x-ratelimit-remaining"),
                  "RateLimit-Remaining"),
    "reset": (("ratelimit-reset", "x-ratelimit-reset"), "RateLimit-Reset"),
    "retry_after": (("retry-after",), "Retry-After"),
}
_DIGITS = re.compile(r"[0-9]+")


def _parse_header_count(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and _DIGITS.fullmatch(raw.strip()):
        try:
            value = int(raw.strip())
        except ValueError:
            return None
    else:
        return None
    return value if 0 <= value <= PROVIDER_COUNT_MAX else None


def _valid_retry_after(raw, now_wall):
    """Canonical raw value to forward, or None when malformed/out of range."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw) if 0 <= raw <= PROVIDER_RETRY_AFTER_MAX_SECONDS else None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if _DIGITS.fullmatch(text):
        try:
            value = int(text)
        except ValueError:
            return None
        return text if value <= PROVIDER_RETRY_AFTER_MAX_SECONDS else None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed is None:
        return None
    try:
        epoch = parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    if not 0 <= epoch <= _EPOCH_MAX:
        return None
    if epoch - float(now_wall) > PROVIDER_RETRY_AFTER_MAX_SECONDS:
        return None
    return text


def sanitize_provider_headers(headers, *, now_wall):
    """Range-check provider headers before they reach the regulator.

    Returns ``(clean_headers, malformed_count)``. Out-of-range values
    (counts above 10^12, Reset/Retry-After above 31 days, dates past 2100)
    and alias sets in conflict are dropped entirely and counted; they can
    never widen a ceiling. ``Reset`` is accepted only as delta-seconds
    (``PROVIDER_RESET_SEMANTICS``); epoch-style values are out of range.
    """
    if headers is None:
        return {}, 0
    if not isinstance(headers, Mapping):
        return {}, 1
    grouped = {name: [] for name in _HEADER_FIELDS}
    for raw_name, raw_value in headers.items():
        if not isinstance(raw_name, str):
            return {}, 1
        lowered = raw_name.strip().lower()
        for field, (aliases, _canonical) in _HEADER_FIELDS.items():
            if lowered in aliases:
                if isinstance(raw_value, (list, tuple)):
                    grouped[field].extend(raw_value)
                else:
                    grouped[field].append(raw_value)
                break
    clean = {}
    malformed = 0
    for field, (_aliases, canonical) in _HEADER_FIELDS.items():
        values = grouped[field]
        if not values:
            continue
        valid = []
        for raw in values:
            if field == "retry_after":
                parsed = _valid_retry_after(raw, now_wall)
                if parsed is None:
                    malformed += 1
                else:
                    valid.append(parsed)
            elif field == "reset":
                number = _parse_header_count(raw)
                if number is None or number > PROVIDER_RESET_MAX_SECONDS:
                    malformed += 1
                else:
                    valid.append(str(number))
            else:
                number = _parse_header_count(raw)
                if number is None:
                    malformed += 1
                else:
                    valid.append(str(number))
        if not valid:
            continue
        if len(set(valid)) > 1:
            malformed += 1
            continue
        clean[canonical] = valid[0]
    return clean, malformed


def _normalize_response(raw):
    """(status, headers, body) for SimulatedResponse / mapping / legacy detail."""
    if isinstance(raw, SimulatedResponse):
        return raw.status, raw.headers, raw.body
    if isinstance(raw, dict) and "status" in raw and ("body" in raw or "detail" in raw):
        return raw.get("status"), raw.get("headers"), raw.get("body", raw.get("detail"))
    return 200, None, raw


def _ledger_send(ledger, identity, attempt_no) -> None:
    if ledger is not None:
        ledger.record_send("detail", identity, attempt_no=attempt_no)


def _ledger_result(ledger, identity, result_class, attempt_no=1) -> None:
    if ledger is not None:
        ledger.record_result("detail", identity, result_class,
                             attempt_no=attempt_no)


def _regulator_wall(regulator) -> float:
    try:
        return float(regulator.snapshot()["saved_wall_seconds"])
    except Exception:  # noqa: BLE001 - wall reading is only a sanitize bound
        return time.time()


def _effective_ceiling(regulator) -> int:
    """F2 resolution: provider Remaining can only lower the adaptive ceiling."""
    remaining = regulator.observability().get("provider_remaining")
    ceiling = regulator.concurrency_limit
    if remaining is not None:
        ceiling = min(ceiling, remaining)
    return ceiling


def _denied_code(reason, last_status) -> str:
    mapping = {
        "http-401": "STOP-AUTH-401",
        "http-403": "STOP-AUTH-403",
        "http-429": "STOP-RATE-429",
        "persistent-timeout": "STOP-DETAIL-TIMEOUT",
        "persistent-5xx": "STOP-DETAIL-5XX",
        "provider-budget-exhausted": "STOP-RATE-429",
        "retry-after": "STOP-RATE-429",
        "cadence-interval": "STOP-RATE-429" if last_status == 429 else "STOP-WAIT-CADENCE",
        "backoff": "STOP-RATE-429" if last_status == 429 else "STOP-WAIT-CADENCE",
        "concurrency-limit": "STOP-WAIT-CADENCE",
        "half-open-probe-in-flight": "STOP-WAIT-CADENCE",
    }
    return mapping.get(reason, "STOP-WAIT-CADENCE")


def capture_details(products, fetch, *, slice_size: int | None = None,
                    details_per_window: int | None = None, known=None,
                    regulator=None, authorize=None, ledger=None,
                    max_attempts_per_product: int = 1,
                    slice_memory_budget_bytes: int | None = None,
                    burst_deadline_seconds: float | None = None,
                    monotonic_clock=None) -> dict:
    """Calls the injected (simulated) transport at most once per attempt.

    `known` is the caller's durable idempotency check (for example an existing
    campaign receipt): known products are counted as reused and never fetched.

    With ``regulator`` (an ``AdaptiveRateRegulator``) every send is admitted
    by ``acquire`` (headers/Retry-After/backoff/breaker/concurrency) and
    closed by exactly one ``record_response``. Answered 429/503-with-
    Retry-After are the only retryable outcomes, up to
    ``max_attempts_per_product`` answered attempts; an uncertainty
    (timeout/exception after sending) is accounted consumed and never
    re-emitted in this burst; 401/403 latch a global stop. Without a
    regulator the legacy single-attempt behaviour is preserved. No real
    transport exists in this module: ``fetch`` is always injected.

    ``burst_deadline_seconds`` is measured as *elapsed monotonic time since
    the burst started* (never as a single wait): accumulated waits and
    transport time count against the same budget.
    """
    if type(max_attempts_per_product) is not int \
            or not 1 <= max_attempts_per_product <= 5:
        raise ValueError("max attempts per product")
    products = list(products)
    reused = 0
    if known is not None:
        remaining = []
        for item in products:
            if known(item):
                reused += 1
                if isinstance(item, dict):
                    _ledger_result(ledger, item.get("identity"), "reused")
            else:
                remaining.append(item)
        products = remaining
    if burst_deadline_seconds is not None and (
            isinstance(burst_deadline_seconds, bool)
            or not isinstance(burst_deadline_seconds, (int, float))
            or not float(burst_deadline_seconds) > 0):
        raise ValueError("burst deadline")
    clock = monotonic_clock or time.monotonic
    deadline = (None if burst_deadline_seconds is None
                else float(burst_deadline_seconds))
    burst_started = None
    if deadline is not None:
        reading = clock()
        if isinstance(reading, bool) or not isinstance(reading, (int, float)):
            raise TypeError("monotonic clock")
        burst_started = float(reading)

    def elapsed_seconds():
        if burst_started is None:
            return None
        reading = clock()
        if isinstance(reading, bool) or not isinstance(reading, (int, float)):
            raise TypeError("monotonic clock")
        return float(reading) - burst_started
    plan = plan_details(products, slice_size=slice_size,
                        details_per_window=details_per_window,
                        slice_memory_budget_bytes=slice_memory_budget_bytes)
    plan["counters"]["reused"] += reused
    plan["counters"]["products_admitted"] += reused
    results = []
    stop_code = None
    header_malformed = 0
    kind = None
    if regulator is not None:
        from .adaptive_rate_regulator import RequestKind
        kind = RequestKind.PRODUCT_DETAIL
    planned = plan["details"]
    for index, item in enumerate(planned):
        if stop_code is not None:
            plan["counters"]["deferred"] += len(planned) - index
            break
        external = item["external_id"]
        identity = item["identity"]
        request_key = f"{item['supplier_store_id']}:{external}"
        attempt_no = 0
        last_status = None
        while attempt_no < max_attempts_per_product:
            elapsed = elapsed_seconds()
            if elapsed is not None and elapsed >= deadline:
                plan["counters"]["wait"] += 1
                results.append({"external_id": external, "state": "wait",
                                "error": "STOP-RATE-429",
                                "wait_seconds": 0.0, "attempts": attempt_no})
                stop_code = "STOP-RATE-429"
                break
            if authorize is not None:
                decision = authorize(item)
                if isinstance(decision, tuple):
                    allowed, auth_code = decision
                else:
                    allowed, auth_code = bool(decision), "STOP-AUTH-SCOPE"
                if not allowed:
                    plan["counters"]["parked"] += 1
                    # No send happened (#799 residual): recording a
                    # "failed" result without record_send would leave
                    # closed > sent for this identity in the ledger.
                    results.append({"external_id": external, "state": "parked",
                                    "error": auth_code, "attempts": attempt_no})
                    if auth_code in GLOBAL_STOP_CODES:
                        stop_code = auth_code
                    break
            if regulator is not None:
                if _effective_ceiling(regulator) < 1:
                    plan["counters"]["wait"] += 1
                    results.append({"external_id": external, "state": "wait",
                                    "error": "STOP-RATE-429",
                                    "attempts": attempt_no})
                    stop_code = "STOP-RATE-429"
                    break
                grant = regulator.acquire(kind, request_key)
                if not grant.allowed:
                    if grant.reason == "duplicate-captured":
                        plan["counters"]["reused"] += 1
                        _ledger_result(ledger, identity, "reused",
                                       attempt_no=attempt_no + 1)
                        results.append({"external_id": external, "state": "reused",
                                        "error": None, "attempts": attempt_no})
                        break
                    code = _denied_code(grant.reason, last_status)
                    plan["counters"]["wait"] += 1
                    results.append({"external_id": external, "state": "wait",
                                    "error": code,
                                    "wait_seconds": grant.wait_seconds,
                                    "attempts": attempt_no})
                    stop_code = code
                    break
            attempt_no += 1
            _ledger_send(ledger, identity, attempt_no)
            try:
                raw = fetch(item)
            except TimeoutError:
                if regulator is not None:
                    regulator.record_response(kind, status=None, headers=None,
                                              key=request_key, timeout=True)
                    _ledger_result(ledger, identity, "uncertain", attempt_no)
                    plan["counters"]["parked"] += 1
                    results.append({"external_id": external, "state": "parked",
                                    "error": "STOP-DETAIL-UNCERTAIN",
                                    "attempts": attempt_no})
                else:
                    _ledger_result(ledger, identity, "uncertain", attempt_no)
                    plan["counters"]["failed"] += 1
                    results.append({"external_id": external, "state": "failed",
                                    "error": "TimeoutError",
                                    "attempts": attempt_no})
                break
            except Exception as error:  # noqa: BLE001 - simulated transport failure
                if regulator is not None:
                    # Uncertain after sending: accounted, never re-emitted.
                    regulator.record_response(kind, status=None, headers=None,
                                              key=request_key, timeout=True)
                    _ledger_result(ledger, identity, "uncertain", attempt_no)
                    plan["counters"]["parked"] += 1
                    results.append({"external_id": external, "state": "parked",
                                    "error": "STOP-DETAIL-UNCERTAIN",
                                    "attempts": attempt_no})
                else:
                    _ledger_result(ledger, identity, "uncertain", attempt_no)
                    plan["counters"]["failed"] += 1
                    results.append({"external_id": external, "state": "failed",
                                    "error": type(error).__name__,
                                    "attempts": attempt_no})
                break
            status, headers, body = _normalize_response(raw)
            if regulator is None:
                if type(status) is not int or not 200 <= status <= 299:
                    _ledger_result(ledger, identity, "failed", attempt_no)
                    plan["counters"]["failed"] += 1
                    results.append({"external_id": external, "state": "failed",
                                    "error": f"STOP-DETAIL-{status}",
                                    "attempts": attempt_no})
                else:
                    _ledger_result(ledger, identity, "answered_2xx", attempt_no)
                    results.append({"external_id": external, "state": "captured",
                                    "detail": body, "attempts": attempt_no})
                break
            if type(status) is not int or not 100 <= status <= 599:
                regulator.record_response(kind, status=None, headers=None,
                                          key=request_key, timeout=True)
                _ledger_result(ledger, identity, "uncertain", attempt_no)
                plan["counters"]["parked"] += 1
                results.append({"external_id": external, "state": "parked",
                                "error": "STOP-DETAIL-UNCERTAIN",
                                "attempts": attempt_no})
                break
            last_status = status
            if 300 <= status <= 399:
                # Headers of a redirect are ignored (NR-21); still close the
                # acquired slot exactly once.
                regulator.record_response(kind, status=status, headers=None,
                                          key=request_key)
                _ledger_result(ledger, identity, "failed", attempt_no)
                plan["counters"]["parked"] += 1
                results.append({"external_id": external, "state": "parked",
                                "error": "STOP-DETAIL-REDIRECT",
                                "attempts": attempt_no})
                break
            clean_headers, malformed = sanitize_provider_headers(
                headers, now_wall=_regulator_wall(regulator))
            header_malformed += malformed
            before_breaker = regulator.breaker_state
            recorded = regulator.record_response(
                kind, status=status, headers=clean_headers or None,
                key=request_key)
            observed = regulator.observability()
            if observed.get("provider_limit") is not None and ledger is not None:
                ledger.mark_provider_limit_communicated()
            if recorded.breaker_state == "open" and before_breaker != "open":
                _ledger_result(ledger, identity, "breaker_open", attempt_no)
            if status in (401, 403):
                _ledger_result(ledger, identity, "failed", attempt_no)
                plan["counters"]["parked"] += 1
                code = f"STOP-AUTH-{status}"
                results.append({"external_id": external, "state": "parked",
                                "error": code, "attempts": attempt_no})
                stop_code = code
                break
            if 200 <= status <= 299:
                if isinstance(body, (bytes, bytearray, str)):
                    decoded = decode_detail(
                        body, supplier_store_id=item["supplier_store_id"],
                        external_id=external)
                    if decoded["state"] == "error_transitorio":
                        _ledger_result(ledger, identity, "failed", attempt_no)
                        plan["counters"]["parked"] += 1
                        results.append({"external_id": external,
                                        "state": "parked",
                                        "error": "STOP-DETAIL-PARTIAL",
                                        "attempts": attempt_no})
                        break
                    body = decoded
                _ledger_result(ledger, identity, "answered_2xx", attempt_no)
                results.append({"external_id": external, "state": "captured",
                                "detail": body, "attempts": attempt_no})
                break
            if status == 429:
                _ledger_result(ledger, identity, "answered_429", attempt_no)
                elapsed = elapsed_seconds()
                if elapsed is not None and recorded.wait_seconds is not None \
                        and elapsed + recorded.wait_seconds > deadline:
                    plan["counters"]["wait"] += 1
                    results.append({"external_id": external, "state": "wait",
                                    "error": "STOP-RATE-429",
                                    "wait_seconds": recorded.wait_seconds,
                                    "attempts": attempt_no})
                    stop_code = "STOP-RATE-429"
                    break
                if attempt_no < max_attempts_per_product:
                    continue
                plan["counters"]["parked"] += 1
                results.append({"external_id": external, "state": "parked",
                                "error": "STOP-RATE-429-EXHAUSTED",
                                "attempts": attempt_no})
                stop_code = "STOP-RATE-429-EXHAUSTED"
                break
            if 500 <= status <= 599:
                _ledger_result(ledger, identity, "answered_5xx", attempt_no)
                # 503 is retryable only with a *valid* Retry-After (treated
                # like 429); any other 5xx is parked for this burst. A
                # single 5xx never stops the burst by itself: only the
                # regulator breaker (persistent failures) does.
                retryable_503 = status == 503 and "Retry-After" in clean_headers
                elapsed = elapsed_seconds()
                if retryable_503 and elapsed is not None \
                        and recorded.wait_seconds is not None \
                        and elapsed + recorded.wait_seconds > deadline:
                    plan["counters"]["wait"] += 1
                    results.append({"external_id": external, "state": "wait",
                                    "error": "STOP-RATE-429",
                                    "wait_seconds": recorded.wait_seconds,
                                    "attempts": attempt_no})
                    stop_code = "STOP-RATE-429"
                    break
                if retryable_503 and attempt_no < max_attempts_per_product:
                    continue
                plan["counters"]["parked"] += 1
                code = ("STOP-RATE-429-EXHAUSTED" if retryable_503
                        else "STOP-DETAIL-5XX")
                results.append({"external_id": external, "state": "parked",
                                "error": code, "attempts": attempt_no})
                if retryable_503:
                    stop_code = code
                break
            _ledger_result(ledger, identity, "failed", attempt_no)
            plan["counters"]["parked"] += 1
            results.append({"external_id": external, "state": "parked",
                            "error": f"STOP-DETAIL-{status}",
                            "attempts": attempt_no})
            break
    return {"plan": plan, "results": results, "stop_code": stop_code,
            "header_malformed": header_malformed,
            "regulator_snapshot": regulator.snapshot() if regulator is not None else None}
