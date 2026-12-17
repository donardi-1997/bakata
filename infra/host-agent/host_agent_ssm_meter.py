"""Offline harness: routine SSM usage per 7/30-day window.

Counts habitual SSM invocations from already-exported CloudTrail and
Cost Explorer records. This module makes no AWS call and reads no secret;
it only aggregates fixture/file input so the post-migration measurement
(baseline, before the split Host Agent: ~8006 ``SendCommand``/30 days,
USD 16.214/30 days) can be repeated after an authorized installation.

Event window: ``(end - days, end]`` -- an event exactly at the window end
counts, one exactly at the start does not. Accepted event shapes are the
CloudTrail lookup envelope (``{"Records": [...]}``) or a bare list; each
record needs a timestamp, an event source and an event name (camelCase or
snake_case). Cost shapes accepted: ``{"date"|"timestamp", "service"|
"service_name", "cost_usd"|"cost_amount"}`` rows.
"""
import argparse
import datetime as dt
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

BASELINE_SEND_COMMAND_30D = 8006
# Baseline already measured before this increment (USD 16,214 in es
# decimal-comma notation).
BASELINE_COST_USD_30D = Decimal("16.214")
SSM_SOURCE = "ssm.amazonaws.com"
ROUTINE_EVENT = "SendCommand"
WINDOWS = (7, 30)


class MeterError(ValueError):
    """Malformed offline input; never carries record payloads."""


def _stamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return dt.datetime.fromtimestamp(value, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise MeterError("invalid-timestamp") from None
    if not isinstance(value, str):
        raise MeterError("invalid-timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MeterError("invalid-timestamp") from None
    if parsed.tzinfo is None:
        raise MeterError("invalid-timestamp")
    return parsed.astimezone(dt.timezone.utc)


def _field(row, *names):
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    raise MeterError("missing-field")


CLOUDTRAIL_SOURCES = ("ssm.amazonaws.com", "ssmmessages.amazonaws.com")
MAX_EXPORT_PAGES = 10000


def _object_no_duplicates(pairs):
    """Strict ``object_pairs_hook``: any duplicated key, any level."""
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def _has_control(value):
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _reject_constant(value):
    # ``NaN``/``Infinity``/``-Infinity`` are Python ``json`` extensions,
    # never valid JSON in a native service page.
    raise ValueError("non-json-constant")


def _strict_loads(text):
    return json.loads(
        text, object_pairs_hook=_object_no_duplicates,
        parse_constant=_reject_constant)


def canonical_event(row):
    """Canonical bytes for one event (stable across exports)."""
    return json.dumps(
        row, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")


# Native ``cloudtrail:LookupEvents`` response shape (CLI ``--output json``
# with ``--no-paginate``: exactly one service page per call). The page
# document carries only ``Events``/``NextToken`` and each event only the
# native members declared by the botocore service model for
# ``cloudtrail.Event``: ``EventId``/``EventTime``/``EventSource``/
# ``EventName``/``ReadOnly`` (a *string*, never a boolean)/
# ``AccessKeyId``/``Username``/``Resources``/``CloudTrailEvent``. There
# is no outer ``AwsRegion`` member in the native model (the region
# lives inside ``CloudTrailEvent`` as ``awsRegion``); camel/snake meter
# aliases belong to the longitudinal ``Records`` meter
# (``normalize_events``), never to A-12.
_NATIVE_EVENT_KEYS = frozenset((
    "EventId", "EventTime", "EventSource", "EventName", "ReadOnly",
    "AccessKeyId", "Username", "Resources", "CloudTrailEvent"))
_NATIVE_EVENT_REQUIRED = frozenset((
    "EventId", "EventTime", "EventSource", "EventName", "CloudTrailEvent"))


def _clean_token(value):
    return (type(value) is str and bool(value) and value == value.strip()
            and not any(ch.isspace() for ch in value)
            and not _has_control(value))


# Inner CloudTrailEvent ``resources`` native schema: every member
# present must belong to it and be a clean string token -- a valid
# ARN beside a numeric or invented-schema member never attests.
_INNER_RESOURCE_KEYS = frozenset(("ARN", "type", "accountId"))


def _resource_list_attributable(value):
    # Inner CloudTrailEvent resources use ARN/type/accountId. The
    # row must carry at least one clean identifying field (ARN or
    # type), admit no member outside that schema, and EVERY member
    # present must be a clean string token.
    if type(value) is not list:
        return False
    for row in value:
        if type(row) is not dict or not row \
                or not set(row) <= _INNER_RESOURCE_KEYS:
            return False
        if not any(_clean_token(row[field]) for field in ("ARN", "type")
                   if field in row):
            return False
        if not all(_clean_token(row[field]) for field in row):
            return False
    return True


def _native_resource_list_attributable(value):
    """Outer LookupEvents ``Resources`` per the native model.

    Each entry is a ``Resource`` object carrying only ``ResourceType``/
    ``ResourceName`` (at least one present), and EVERY member
    present must be a clean string token -- one valid member beside
    a non-string/invalid one never attests the entry. Inner
    ``CloudTrailEvent`` resources keep the looser attributable shape in
    ``_resource_list_attributable``; the outer list admits no invented
    keys.
    """
    if type(value) is not list:
        return False
    for row in value:
        if type(row) is not dict or not row \
                or not set(row) <= {"ResourceType", "ResourceName"}:
            return False
        if not all(_clean_token(row[field]) for field in row):
            return False
    return True


# Closed set of known CloudTrail ``userIdentity`` types, each with
# attribution sufficient PER TYPE under the native userIdentity
# model (see :func:`_identity_attributable`): a native principalId
# or ARN alone suffices; a bare name/session/subject does NOT --
# userName only together with its accountId, a sessionName only
# together with accountId AND the role it was assumed from, and a
# web-identity subject only together with its provider. accountId
# ALONE suffices only for AWSAccount/AWSService, whose principal
# IS that account; for Root/IAMUser/AssumedRole/FederatedUser/
# WebIdentityUser an accountId alone names an account, not the
# actor or session that acted. A type outside this set (or a known
# type without a sufficient combination) is unattributed and blocks
# the A-12 PASS. Extending the set requires reviewed evidence of
# the new type's attribution fields.
_IDENTITY_KNOWN_TYPES = frozenset((
    "Root", "IAMUser", "AssumedRole", "FederatedUser", "AWSAccount",
    "AWSService", "WebIdentityUser"))
# Every identity member that carries identifying value, when
# present, must be a clean token (a valid identifier beside a
# non-string one never attests).
_IDENTITY_TOKEN_FIELDS = (
    "principalId", "accountId", "arn", "userName", "sessionName",
    "subjectFromWebIdentityToken", "accessKeyId", "role", "roleName",
    "roleArn", "provider", "providerName", "providerId", "issuer",
    "identityProvider", "webIdentityProvider", "providerArn",
    "identityProviderArn", "tokenIssuer")


def _identity_attributable(identity):
    """Sufficient attribution for one native ``userIdentity``.

    Per type: Root needs principalId/ARN (its principal is the
    account root, identified by principalId -- accountId alone is
    not accepted); IAMUser and FederatedUser need principalId/ARN
    or accountId+userName; AssumedRole needs principalId/ARN or
    accountId+role+sessionName (a sessionName alone, or with only
    an accountId, does not link the session to its role);
    WebIdentityUser needs principalId/ARN, accountId+userName, or
    provider+subjectFromWebIdentityToken (a subject or userName
    alone, with no provider/account link, never attributes);
    AWSAccount/AWSService may attribute on accountId alone (the
    account IS their principal), or principalId/ARN.
    """
    kind = identity.get("type")

    def tok(field):
        return _clean_token(identity.get(field))

    if kind == "Root":
        return tok("principalId") or tok("arn")
    if kind in ("IAMUser", "FederatedUser"):
        return (tok("principalId") or tok("arn")
                or (tok("accountId") and tok("userName")))
    if kind == "AssumedRole":
        return (tok("principalId") or tok("arn")
                or (tok("accountId") and tok("sessionName")
                    and (tok("role") or tok("roleName")
                         or tok("roleArn"))))
    if kind == "WebIdentityUser":
        provider = any(tok(field) for field in (
            "provider", "providerName", "providerId", "issuer",
            "identityProvider", "webIdentityProvider", "providerArn",
            "identityProviderArn", "tokenIssuer"))
        return (tok("principalId") or tok("arn")
                or (tok("accountId") and tok("userName"))
                or (provider and tok("subjectFromWebIdentityToken")))
    if kind in ("AWSAccount", "AWSService"):
        return tok("accountId") or tok("principalId") or tok("arn")
    return False


def _event_attributable(row):
    """Native LookupEvents attribution: identity, time, source, name.

    Required: ``EventId`` (no controls/whitespace), a string
    ``EventTime`` with timezone, ``EventSource``/``EventName`` tokens and
    a ``CloudTrailEvent`` string that strict-parses to a document naming
    the same source/name, the *same instant* (inner ``eventTime`` must
    equal the outer ``EventTime``) and a ``userIdentity`` whose
    ``type`` is in the closed known set and which carries at least
    one of that type's minimum attribution fields (principal/
    account/ARN/user name per type; unknown type or no attribution
    field is unattributed). ``ReadOnly`` is a native string token when present
    (never a boolean); ``AccessKeyId``/``Username`` are clean tokens
    when present. Outer ``Resources`` follow the native Resource shape;
    inner resources are validated whenever present. Alias spellings
    (``eventTime`` etc.) are not accepted here.
    """
    if type(row) is not dict or not set(row) <= _NATIVE_EVENT_KEYS \
            or not _NATIVE_EVENT_REQUIRED <= set(row):
        return False
    if not _clean_token(row["EventId"]):
        return False
    if type(row["EventTime"]) is not str:
        return False
    try:
        outer_time = _stamp(row["EventTime"])
    except (MeterError, OverflowError, OSError, ValueError):
        return False
    source, name = row["EventSource"], row["EventName"]
    if not _clean_token(source) or not _clean_token(name):
        return False
    # Native ``ReadOnly`` is a string in the service model; a boolean
    # (or number) here is a fabricated shape, never the native page.
    if "ReadOnly" in row and not _clean_token(row["ReadOnly"]):
        return False
    for field in ("AccessKeyId", "Username"):
        if field in row and not _clean_token(row[field]):
            return False
    if "Resources" in row and not _native_resource_list_attributable(
            row["Resources"]):
        return False
    inner_raw = row["CloudTrailEvent"]
    if (type(inner_raw) is not str or not inner_raw
            or inner_raw != inner_raw.strip()):
        return False
    try:
        inner = _strict_loads(inner_raw)
    except ValueError:
        return False
    if type(inner) is not dict \
            or not {"userIdentity", "eventSource", "eventName",
                    "eventTime"} <= set(inner):
        return False
    if inner["eventSource"] != source or inner["eventName"] != name:
        return False
    # The inner time must be a native STRING stamp (never a numeric
    # epoch, although the longitudinal meter accepts epochs): only
    # a string is compared as an instant against the outer time.
    if type(inner["eventTime"]) is not str:
        return False
    try:
        inner_time = _stamp(inner["eventTime"])
    except (MeterError, OverflowError, OSError, ValueError):
        return False
    # Interior/exterior time must be the same instant: an event whose
    # inner document disagrees with its outer ``EventTime`` cannot be
    # attributed to the consulted window.
    if inner_time != outer_time:
        return False
    identity = inner["userIdentity"]
    if type(identity) is not dict or not identity \
            or not _clean_token(identity.get("type")):
        return False
    # Attribution sufficient PER TYPE (closed set): unknown types
    # and known types without an actor/session identifier field
    # stay unattributed and block the PASS -- for user/role types
    # an accountId alone is not an identifier. Every identity
    # token field PRESENT must additionally be a clean string
    # token -- a valid field beside a non-string one does not
    # attest.
    if identity.get("type") not in _IDENTITY_KNOWN_TYPES:
        return False
    if not _identity_attributable(identity):
        return False
    for field in _IDENTITY_TOKEN_FIELDS:
        if field in identity and not _clean_token(identity[field]):
            return False
    if not _clean_token(inner.get("eventVersion")) \
            and "eventVersion" in inner:
        return False
    if "resources" in inner and not _resource_list_attributable(
            inner["resources"]):
        return False
    return True


def parse_cloudtrail_page(raw, *, source=None):
    """Validate one exported CloudTrail page; return ``(events, token)``.

    ``source`` is the consulted EventSource for this page: every
    event's native ``EventSource`` must equal it, so a page fetched
    for one source can never be counted under another.

    Exactly one JSON object per page under the strict parser
    (concatenated documents, duplicated keys at any level and the
    non-JSON constants ``NaN``/``Infinity`` are rejected),
    ``Events`` must be a list of native attributable objects
    (``EventId``/``EventTime``/``EventSource``/``EventName`` plus a
    strict ``CloudTrailEvent`` carrying identity -- an event that
    cannot be attributed to a window/source/name/identity aborts
    the export), and ``NextToken`` -- when present at all -- must be
    a non-empty string without surrounding whitespace or control
    characters. ``NextToken: false`` (or null/a number) is invalid,
    never an implicit end-of-pages: only an absent token ends
    pagination. The page document itself may carry only the native
    ``Events``/``NextToken`` keys.
    """
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeError:
            raise MeterError("invalid-page-json") from None
    elif isinstance(raw, str):
        text = raw
    else:
        raise MeterError("invalid-page-json")
    if not text.strip():
        raise MeterError("invalid-page-json")
    try:
        doc = _strict_loads(text)
    except ValueError:
        raise MeterError("invalid-page-json") from None
    if type(doc) is not dict or not set(doc) <= {"Events", "NextToken"} \
            or "Events" not in doc:
        raise MeterError("invalid-page-document")
    events = doc.get("Events")
    if type(events) is not list or any(type(row) is not dict for row in events):
        raise MeterError("invalid-page-events")
    if any(not _event_attributable(row) for row in events):
        raise MeterError("invalid-page-event-attribution")
    if source is not None and any(
            row.get("EventSource") != source for row in events):
        raise MeterError("invalid-page-event-source")
    if "NextToken" not in doc:
        return events, None
    token = doc["NextToken"]
    if (type(token) is not str or not token or token != token.strip()
            or any(ch.isspace() for ch in token) or _has_control(token)):
        raise MeterError("invalid-next-token")
    return events, token


def collect_cloudtrail_events(fetch_page, *, sources=CLOUDTRAIL_SOURCES):
    """Paginate every source to exhaustion or raise ``MeterError``.

    ``fetch_page(source, token)`` returns the raw page text/bytes, or
    ``(success, raw)``; anything but an explicit success value, any
    fetch exception, any invalid page, and any repeated token aborts
    the whole collection -- a partial export can never be counted as
    a complete zero.
    """
    result = {}
    for source in sources:
        token = None
        seen_tokens = set()
        events = []
        pages = 0
        while True:
            pages += 1
            if pages > MAX_EXPORT_PAGES:
                raise MeterError("export-pagination-unbounded")
            try:
                page = fetch_page(source, token)
            except MeterError:
                raise
            except Exception:
                raise MeterError("export-page-fetch-failed") from None
            if isinstance(page, tuple):
                if len(page) != 2 or page[0] is not True:
                    raise MeterError("export-page-fetch-failed")
                page = page[1]
            page_events, next_token = parse_cloudtrail_page(
                page, source=source)
            events.extend(page_events)
            if next_token is None:
                break
            if next_token in seen_tokens:
                raise MeterError("export-repeated-next-token")
            seen_tokens.add(next_token)
            token = next_token
        result[source] = {"events": events, "pages": pages}
    return result


def canonical_export_bytes(result, source):
    """Canonical per-source bytes of one exhausted export.

    One canonical JSON line per event in page order; callers compare
    these bytes (or their SHA-256) per source, never raw page text.
    """
    row = result[source]
    return b"".join(canonical_event(event) + b"\n"
                    for event in row["events"])


def exports_identical(first, second, *, sources=CLOUDTRAIL_SOURCES):
    """True only when both exports succeeded and match per source.

    Both results must carry exactly the expected sources, each with
    at least one exhausted page; a missing/incomplete source raises
    ``MeterError`` (never declares an incomplete export identical),
    while complete-but-different exports return False. Identity is
    byte identity of the canonical per-source export, so event key
    order in the raw pages cannot fabricate or hide a difference.
    """
    for label, result in (("first", first), ("second", second)):
        if type(result) is not dict or set(result) != set(sources):
            raise MeterError("export-incomplete-" + label)
        for source in sources:
            row = result[source]
            if type(row) is not dict or type(row.get("events")) is not list \
                    or type(row.get("pages")) is not int \
                    or isinstance(row.get("pages"), bool) \
                    or row["pages"] < 1:
                raise MeterError("export-incomplete-" + label)
    return all(canonical_export_bytes(first, source)
               == canonical_export_bytes(second, source)
               for source in sources)


def _records(document):
    if type(document) is list:
        return document
    if type(document) is dict and type(document.get("Records")) is list:
        return document["Records"]
    raise MeterError("invalid-events-document")


def normalize_events(document):
    rows = []
    for raw in _records(document):
        if type(raw) is not dict:
            raise MeterError("invalid-event")
        rows.append({
            "time": _stamp(_field(raw, "eventTime", "event_time", "timestamp",
                                  "time", "date")),
            "source": _field(raw, "eventSource", "event_source", "source"),
            "name": _field(raw, "eventName", "event_name", "name"),
        })
    return rows


def _cost_rows(document):
    if type(document) is list:
        return document
    if type(document) is dict and type(document.get("records")) is list:
        return document["records"]
    raise MeterError("invalid-costs-document")


def normalize_costs(document):
    rows = []
    for raw in _cost_rows(document):
        if type(raw) is not dict:
            raise MeterError("invalid-cost-record")
        service = str(_field(raw, "service", "service_name", "ServiceName"))
        lowered = service.lower()
        is_ssm = ("ssm" in lowered or "simple systems manager" in lowered
                  or lowered == SSM_SOURCE)
        amount = _field(raw, "cost_usd", "cost_amount", "cost", "amount")
        try:
            value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        except InvalidOperation:
            raise MeterError("invalid-cost-amount") from None
        rows.append({"time": _stamp(_field(raw, "date", "timestamp", "time")),
                     "ssm": is_ssm, "cost_usd": value})
    return rows


def _window(events, costs, end, days, *, costs_provided):
    start = end - dt.timedelta(days=days)
    inside = [row for row in events if start < row["time"] <= end]
    ssm = [row for row in inside if row["source"] == SSM_SOURCE]
    if not costs_provided:
        # No cost sample was supplied: report null, never an
        # invented USD 0 (which would fabricate a negative delta
        # against the baseline).
        cost_text = None
    else:
        cost = sum((row["cost_usd"] for row in costs
                    if row["ssm"] and start < row["time"] <= end), Decimal("0"))
        cost_text = str(cost)
    return {"days": days, "start": start.isoformat(), "end": end.isoformat(),
            "ssm_events": len(ssm),
            "send_command": sum(1 for row in ssm if row["name"] == ROUTINE_EVENT),
            "start_session": sum(1 for row in ssm if row["name"] == "StartSession"),
            "ssm_cost_usd": cost_text}


def usage_report(events_document, *, as_of, costs_document=None,
                 baseline_send_command_30d=BASELINE_SEND_COMMAND_30D,
                 baseline_cost_usd_30d=BASELINE_COST_USD_30D):
    """Aggregate routine SSM usage for the 7- and 30-day windows ending at ``as_of``."""
    end = _stamp(as_of.isoformat() if isinstance(as_of, dt.datetime) else as_of)
    events = normalize_events(events_document)
    costs_provided = costs_document is not None
    costs = normalize_costs(costs_document) if costs_provided else []
    windows = {str(days): _window(events, costs, end, days,
                                  costs_provided=costs_provided)
               for days in WINDOWS}
    baseline = Decimal(str(baseline_send_command_30d))
    count30 = Decimal(windows["30"]["send_command"])
    baseline_cost = (baseline_cost_usd_30d if isinstance(baseline_cost_usd_30d, Decimal)
                     else Decimal(str(baseline_cost_usd_30d)))
    cost30 = (Decimal(windows["30"]["ssm_cost_usd"])
              if windows["30"]["ssm_cost_usd"] is not None else None)
    return {
        "as_of": end.isoformat(),
        "windows": windows,
        "baseline": {
            "send_command_30d": int(baseline),
            "cost_usd_30d": str(baseline_cost),
            "send_command_per_day": str(baseline / Decimal(30)),
        },
        "delta_30d": {
            "send_command": int(count30 - baseline),
            # Null without a cost sample: the baseline stays as the
            # reference above, but no delta is invented from it.
            "cost_usd": (str(cost30 - baseline_cost)
                         if cost30 is not None else None),
        },
        "routine_event": ROUTINE_EVENT,
        "source": SSM_SOURCE,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True,
                        help="JSON file: CloudTrail Records list or bare list")
    parser.add_argument("--costs", default=None,
                        help="optional JSON file: Cost Explorer rows")
    parser.add_argument("--as-of", default=None,
                        help="ISO-8601 window end (default: latest event time)")
    args = parser.parse_args(argv)
    try:
        events = _strict_loads(
            Path(args.events).read_text(encoding="utf-8"))
        costs = (_strict_loads(Path(args.costs).read_text(encoding="utf-8"))
                 if args.costs else None)
        if args.as_of:
            as_of = args.as_of
        else:
            rows = normalize_events(events)
            if not rows:
                raise MeterError("invalid-events-document")
            as_of = max(row["time"] for row in rows)
        report = usage_report(events, as_of=as_of, costs_document=costs)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, MeterError)
                          else "meter-input-invalid"}, sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
