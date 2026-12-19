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
import math
from pathlib import Path
import re
import unicodedata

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
    return any(unicodedata.category(ch).startswith("C") for ch in value)


def _reject_constant(value):
    # ``NaN``/``Infinity``/``-Infinity`` are Python ``json`` extensions,
    # never valid JSON in a native service page.
    raise ValueError("non-json-constant")


def _strict_loads(text):
    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("json-number-overflow")
        return number

    return json.loads(
        text, object_pairs_hook=_object_no_duplicates,
        parse_constant=_reject_constant, parse_float=finite)


_EXACT_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")


def exact_stamp(value):
    """ISO instant without truncation, normalization of offsets, or epochs."""
    if type(value) is not str or not _EXACT_STAMP.fullmatch(value):
        raise MeterError("invalid-native-timestamp")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            dt.timezone.utc)
    except (OverflowError, ValueError):
        raise MeterError("invalid-native-timestamp") from None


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


# Closed set of known CloudTrail ``userIdentity`` types. Every
# identifying field PRESENT must carry its NATIVE shape for the type
# (accountId is a 12-digit account; principalId carries the type's
# native principal form -- ``AIDA``+17 for an IAM user,
# ``<roleId>:<sessionName>`` (AROA+17 + session) for an assumed-role
# or web-identity session, ``<accountId>:<name>`` for a federated
# user; an ARN parses with a coherent partition/service/region/
# account/resource for the type, and STS session ARNs carry the
# FULL ``assumed-role/<role>/<session>`` resource) and cross-field
# values must agree (ARN account == accountId -- for AWSService
# too --, principal account/role/session parts == accountId/
# roleId/roleName/sessionName and, DIRECTLY, the ARN's account and
# role/session/name segments, roleArn partition and account ==
# the session ARN's, provider aliases == issuer). A clean but
# unscoped token -- any string in the right key -- or a bare role
# unique id where the native form carries the session therefore
# never attests, and neither do alias fields
# (``role``/``roleArn``/``provider``/...) on their own: they count
# only when they match the native linked value. Sufficient
# combinations PER TYPE (see :func:`_identity_attributable`) --
# COMPLETE forms only, no partials: Root native principal/ARN
# with account; IAMUser native principal/ARN (or
# account+userName); AssumedRole ONLY principal-with-session AND
# the FULL session ARN, cotejados entre sí (account, partition
# via roleArn, role, session); WebIdentityUser the same complete
# session pair PLUS native provider (``issuer``,
# authority-validated)+subject+accountId; FederatedUser the
# native ``<account>:<name>`` principal cotejado DIRECTLY against
# accountId/userName/ARN; AWSService the export form with numeric
# account principalId, ARN and accountId ALL present and equal;
# accountId ALONE only for AWSAccount (whose account IS its
# principal).
# Extending the set requires reviewed evidence of the new type's
# native attribution fields.
_IDENTITY_KNOWN_TYPES = frozenset((
    "Root", "IAMUser", "AssumedRole", "FederatedUser", "AWSAccount",
    "AWSService", "WebIdentityUser"))
# Every identity member that carries identifying value, when
# present, must be a clean token IN ITS NATIVE SHAPE (a valid
# identifier beside a non-string/unscoped one never attests).
_IDENTITY_TOKEN_FIELDS = (
    "principalId", "accountId", "arn", "userName", "sessionName",
    "subjectFromWebIdentityToken", "accessKeyId", "role", "roleName",
    "roleArn", "roleId", "provider", "providerName", "providerId",
    "issuer", "identityProvider", "webIdentityProvider", "providerArn",
    "identityProviderArn", "tokenIssuer")
_PROVIDER_ALIASES = (
    "provider", "providerName", "providerId", "identityProvider",
    "webIdentityProvider", "providerArn", "identityProviderArn",
    "tokenIssuer")
_ROLE_TYPES = ("AssumedRole", "WebIdentityUser")
_ROLE_FIELDS = {"role", "roleArn", "roleId", "roleName", "sessionName"}
_WEB_FIELDS = {"issuer", "subjectFromWebIdentityToken", *_PROVIDER_ALIASES}
# ``onBehalfOf`` (IAM Identity Center sessions) and ``inScopeOf`` (credentials
# issued to a hybrid managed node) are real CloudTrail members observed in
# native LookupEvents/trail output. They are NOT identifying fields: they only
# ever annotate a role session, so they are admitted ONLY after their closed
# shape is validated by :func:`_identity_extension_reason`.
_IDENTITY_EXTENSIONS = ("onBehalfOf", "inScopeOf")
_IDENTITY_FIELDS = {"type", *_IDENTITY_TOKEN_FIELDS, "sessionContext", "invokedBy",
                    *_IDENTITY_EXTENSIONS}
_ACCOUNT12 = re.compile(r"[0-9]{12}")
# Identity Center user id: a UUID (older instances prefix it with 10 hex + '-').
_IDC_USER_ID = re.compile(
    r"(?:[0-9a-f]{10}-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_IDENTITYSTORE_ARN = re.compile(
    r"arn:(aws|aws-cn|aws-us-gov):identitystore::([0-9]{12}):identitystore/d-[0-9a-f]{10}")
_IDC_INSTANCE_ARN = re.compile(
    r"arn:(aws|aws-cn|aws-us-gov):sso:::instance/ssoins-[0-9a-f]{16}")
_MANAGED_INSTANCE_ARN = re.compile(
    r"arn:(aws|aws-cn|aws-us-gov):ssm:([a-z]{2}-[a-z]+-[0-9]+|us-gov-[a-z]+-[0-9]+)"
    r":([0-9]{12}):managed-instance/(mi-[0-9a-f]{17})")
# Closed set of ``inScopeOf.issuerType`` values seen in real events.
_IN_SCOPE_ISSUER_TYPES = frozenset(("AWS::SSM::ManagedInstance",))
_USER_UID = re.compile(r"AIDA[A-Z0-9]{17}")
_ROLE_UID = re.compile(r"AROA[A-Z0-9]{17}")
# Native assumed-role/web-identity principalId: the role unique id
# PLUS the session name (``<roleId>:<sessionName>``) -- a bare AROA
# id is never the native principal form for those types.
_ROLE_SESSION_PRINCIPAL = re.compile(
    r"(AROA[A-Z0-9]{17}):([A-Za-z0-9_=,.@+\-]{2,64})")
# Native federated-user principalId: ``<accountId>:<name>`` -- never
# an AIDA/AROA unique-id prefix.
_FED_PRINCIPAL = re.compile(
    r"([0-9]{12}):([A-Za-z0-9_=,.@+\-]{1,64})")
_ACCESS_KEY = re.compile(
    r"(?:ABIA|ACCA|AKIA|ASIA)"
    r"[A-Z0-9]{16}")
# IAM user/role names and STS session names (no path separators).
_IAM_NAME = re.compile(r"[A-Za-z0-9_=,.@+\-]{1,64}")
_SESSION_NAME = re.compile(r"[A-Za-z0-9_=,.@+\-]{2,64}")
# Web-identity subjects (e.g. ``system:serviceaccount:ns:sa``):
# clean, no whitespace or controls. The issuer is validated as a
# native provider authority by :func:`_issuer_valid` below (an
# https URL or bare host whose AUTHORITY is a dotted host with
# valid labels -- no userinfo, port, underscore or empty label --
# so a look-alike authority never attests).
_SUBJECT = re.compile(r"[A-Za-z0-9:._@+\-/=]{1,256}")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?")
_TLD = re.compile(r"[A-Za-z]{2,}")
_PARTITIONS = frozenset(("aws", "aws-cn", "aws-us-gov"))
_REGION = re.compile(r"(?:[a-z]{2}-[a-z]+-|us-gov-[a-z]+-)[0-9]+")


def partition_for(region):
    if region.startswith("cn-"):
        return "aws-cn"
    if region.startswith("us-gov-"):
        return "aws-us-gov"
    return "aws"


def _parse_arn(value):
    """Native ARN fields, or ``None`` when the shape is not native."""
    if not _clean_token(value):
        return None
    parts = value.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn":
        return None
    _scheme, partition, service, region, account, resource = parts
    if partition not in _PARTITIONS or not _ACCOUNT12.fullmatch(account):
        return None
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?", service):
        return None
    if region and not _REGION.fullmatch(region):
        return None
    if not resource or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F
                            for ch in resource):
        return None
    return {"partition": partition, "service": service, "region": region,
            "account": account, "resource": resource}


def _issuer_valid(value):
    """Native web-identity issuer with a validated AUTHORITY.

    Accepts an ``https://`` URL or a bare host token whose authority
    (everything before the first ``/``) is a dotted host name with
    valid labels and an alphabetic TLD. Userinfo (``@``), a port
    (``:``), backslashes, query/fragment markers, empty or
    hyphen-edged labels and underscore hosts are rejected: the
    authority of the provider must be exactly the host named, never
    a look-alike smuggled past a suffix check.
    """
    if not _clean_token(value):
        return False
    if "\\" in value or "?" in value or "#" in value:
        return False
    rest = value
    if "://" in rest:
        scheme, rest = rest.split("://", 1)
        if scheme != "https" or not rest:
            return False
    elif rest.startswith("//"):
        return False
    authority, _, path = rest.partition("/")
    if not authority or "@" in authority or ":" in authority:
        return False
    if path and any(part in ("", ".", "..") for part in path.split("/")):
        return False
    labels = authority.split(".")
    if len(labels) < 2 or not _TLD.fullmatch(labels[-1]):
        return False
    return all(1 <= len(label) <= 63 and _HOST_LABEL.fullmatch(label)
               for label in labels)


def _arn_resource_parts(arn, service, prefix):
    """``prefix`` resource segments of ``arn`` (service/prefix checked)."""
    if (arn is None or arn["service"] != service or arn["region"]
            or not arn["resource"].startswith(prefix)):
        return None
    return arn["resource"][len(prefix):].split("/")


def _iam_name(value):
    return type(value) is str and bool(_IAM_NAME.fullmatch(value))


def _iam_path(parts):
    return (parts and _iam_name(parts[-1])
            and all(part and part not in (".", "..")
                    and all(33 <= ord(char) <= 126 for char in part)
                    for part in parts[:-1]))


def _provider_matches(value, issuer, actor_arn, *, arn_required=False):
    authority = issuer.removeprefix("https://")
    provider = _parse_arn(value)
    if provider:
        parts = _arn_resource_parts(provider, "iam", "oidc-provider/")
        return (parts is not None and actor_arn is not None
                and provider["partition"] == actor_arn["partition"]
                and provider["account"] == actor_arn["account"]
                and "/".join(parts) == authority)
    return (not arn_required and _issuer_valid(value)
            and value.removeprefix("https://") == authority)


def _identity_extension_reason(identity):
    """Precise reason when ``userIdentity`` carries an unadmitted member.

    Returns ``None`` when every member is either a known identity field or a
    validated extension. ``onBehalfOf`` must be exactly the Identity Center
    triple ``{userId, identityStoreArn, identityCenterInstanceArn}`` on an
    ``AssumedRole`` session, with native shapes and one partition. ``inScopeOf``
    must be exactly ``{issuerType, credentialsIssuedTo}`` on an ``AssumedRole``
    session: the issuer type is in a closed set and the credentials were issued
    to the managed node that IS the session (``assumed-role/<role>/<mi-id>``),
    in the session's own account and partition. Anything else -- including any
    unknown member -- is refused with a constant reason (values are never echoed).
    """
    if type(identity) is not dict:
        return "invalid-identity-shape"
    if any(type(key) is not str for key in identity):
        return "invalid-identity-unknown-field"
    if set(identity) - _IDENTITY_FIELDS:
        return "invalid-identity-unknown-field"
    kind = identity.get("type")
    actor = _parse_arn(identity.get("arn")) if "arn" in identity else None
    if "onBehalfOf" in identity:
        value = identity["onBehalfOf"]
        if kind != "AssumedRole":
            return "invalid-identity-on-behalf-of-type"
        if type(value) is not dict or set(value) != {
                "userId", "identityStoreArn", "identityCenterInstanceArn"}:
            return "invalid-identity-on-behalf-of-shape"
        user = value["userId"]
        if not (type(user) is str and _IDC_USER_ID.fullmatch(user)):
            return "invalid-identity-on-behalf-of-user-id"
        store = value["identityStoreArn"]
        store_match = (_IDENTITYSTORE_ARN.fullmatch(store) if type(store) is str else None)
        if store_match is None:
            return "invalid-identity-on-behalf-of-identity-store-arn"
        instance = value["identityCenterInstanceArn"]
        instance_match = (_IDC_INSTANCE_ARN.fullmatch(instance)
                          if type(instance) is str else None)
        if instance_match is None:
            return "invalid-identity-on-behalf-of-instance-arn"
        if actor is not None and not (
                store_match.group(1) == instance_match.group(1) == actor["partition"]):
            return "invalid-identity-on-behalf-of-partition"
    if "inScopeOf" in identity:
        value = identity["inScopeOf"]
        if kind != "AssumedRole":
            return "invalid-identity-in-scope-of-type"
        if type(value) is not dict or set(value) != {"issuerType", "credentialsIssuedTo"}:
            return "invalid-identity-in-scope-of-shape"
        if type(value["issuerType"]) is not str \
                or value["issuerType"] not in _IN_SCOPE_ISSUER_TYPES:
            return "invalid-identity-in-scope-of-issuer-type"
        issued = value["credentialsIssuedTo"]
        match = _MANAGED_INSTANCE_ARN.fullmatch(issued) if type(issued) is str else None
        if match is None:
            return "invalid-identity-in-scope-of-credentials-issued-to"
        partition, _region, account, node = match.groups()
        segments = (_arn_resource_parts(actor, "sts", "assumed-role/")
                    if actor is not None else None)
        if (actor is None or not segments or len(segments) != 2
                or partition != actor["partition"] or account != actor["account"]
                or segments[1] != node):
            return "invalid-identity-in-scope-of-session-mismatch"
    return None


def _identity_native_fields(identity):
    """Every identifying field present has its type's native shape.

    Returns ``False`` for any unscoped/invented value (wrong unique-id
    prefix or length, non-12-digit account, ARN incoherent with the
    type, alias disagreeing with the native linked value, ...), so a
    valid field beside an invented one never attests. Unknown extra
    members (``sessionContext`` and kin) are not identifying fields
    here and are left to their own validators.
    """
    kind = identity.get("type")
    if (_identity_extension_reason(identity) is not None
            or (kind not in _ROLE_TYPES and _ROLE_FIELDS & identity.keys())
            or (kind != "WebIdentityUser" and _WEB_FIELDS & identity.keys())
            or (kind not in ("Root", "IAMUser", "FederatedUser") and "userName" in identity)):
        return False
    if "invokedBy" in identity and not _issuer_valid(identity["invokedBy"]):
        return False

    def raw(field):
        return identity.get(field)

    def present(field):
        return field in identity

    if present("accountId") and not (
            type(raw("accountId")) is str
            and _ACCOUNT12.fullmatch(raw("accountId"))):
        return False
    account = raw("accountId") if _clean_token(raw("accountId")) else None
    arn = _parse_arn(raw("arn")) if present("arn") else None
    if present("arn") and arn is None:
        return False
    # ARN account must be the declared accountId -- for AWSService
    # too: a service principal's ARN names its (service) account,
    # and a discordant account never attests.
    if (arn is not None and account is not None
            and arn["account"] != account):
        return False
    principal = raw("principalId")
    principal_role_id = principal_session = None
    fed_account = fed_name = None
    if present("principalId"):
        if kind == "Root" or kind == "AWSAccount":
            ok = type(principal) is str and bool(
                _ACCOUNT12.fullmatch(principal))
            if ok and account is not None and principal != account:
                return False
        elif kind == "IAMUser":
            ok = type(principal) is str and bool(
                _USER_UID.fullmatch(principal))
        elif kind == "FederatedUser":
            # Native form ``<accountId>:<name>``; its account part
            # must be the declared accountId and its name part the
            # declared userName whenever those are present.
            match = (_FED_PRINCIPAL.fullmatch(principal)
                     if type(principal) is str else None)
            ok = match is not None
            if ok:
                fed_account, fed_name = match.groups()
            if ok and account is not None and match.group(1) != account:
                return False
            if ok and present("userName") \
                    and match.group(2) != raw("userName"):
                return False
        elif kind in ("AssumedRole", "WebIdentityUser"):
            # Native form ``<roleId>:<sessionName>`` -- a bare role
            # unique id (or a session that disagrees with the
            # ARN/sessionName below) is never native for the type.
            match = (_ROLE_SESSION_PRINCIPAL.fullmatch(principal)
                     if type(principal) is str else None)
            ok = match is not None
            if ok:
                principal_role_id, principal_session = match.groups()
        elif kind == "AWSService":
            # The export form's service principalId is the numeric
            # account id: a present principalId joins the account
            # cotejo UNCONDITIONALLY (a service-host token beside
            # an account/ARN is not the native export form and
            # never silently bypasses the equality).
            ok = (type(principal) is str
                  and bool(_ACCOUNT12.fullmatch(principal)))
            if ok:
                if account is not None and principal != account:
                    return False
                if arn is not None and principal != arn["account"]:
                    return False
        else:
            ok = False
        if not ok:
            return False
    if present("accessKeyId") and not (
            type(raw("accessKeyId")) is str
            and _ACCESS_KEY.fullmatch(raw("accessKeyId"))):
        return False
    if present("userName") and not _iam_name(raw("userName")):
        return False
    if present("sessionName") and not (
            type(raw("sessionName")) is str
            and _SESSION_NAME.fullmatch(raw("sessionName"))):
        return False
    if present("roleName") and not _iam_name(raw("roleName")):
        return False
    if present("roleId") and not (
            type(raw("roleId")) is str
            and _ROLE_UID.fullmatch(raw("roleId"))):
        return False
    if present("roleId") and present("principalId"):
        # AssumedRole/WebIdentityUser principalId is
        # ``<roleId>:<session>``: cotejar against its role part.
        expected_role = principal_role_id \
            if kind in ("AssumedRole", "WebIdentityUser") else principal
        if raw("roleId") != expected_role:
            return False
    if present("subjectFromWebIdentityToken") and not (
            type(raw("subjectFromWebIdentityToken")) is str
            and _SUBJECT.fullmatch(raw("subjectFromWebIdentityToken"))):
        return False
    if present("issuer") and not _issuer_valid(raw("issuer")):
        return False
    # ARN shape per type.
    if arn is not None:
        if kind == "Root" or kind == "AWSAccount":
            if not (arn["service"] == "iam" and not arn["region"]
                    and arn["resource"] == "root"):
                return False
        elif kind == "IAMUser":
            segs = _arn_resource_parts(arn, "iam", "user/")
            if not _iam_path(segs):
                return False
            if present("userName") and segs[-1] != raw("userName"):
                return False
        elif kind == "FederatedUser":
            segs = _arn_resource_parts(arn, "sts", "federated-user/")
            if (not segs or len(segs) != 1
                    or not _SESSION_NAME.fullmatch(segs[0])):
                return False
            if present("userName") and segs[0] != raw("userName"):
                return False
            # DIRECT principal<->ARN cotejo (no userName
            # intermediary): the native principal's account and
            # name must be the ARN's account and federated-user
            # name themselves.
            if fed_account is not None and (
                    arn["account"] != fed_account or segs[0] != fed_name):
                return False
        elif kind in ("AssumedRole", "WebIdentityUser"):
            # The FULL session ARN: ``assumed-role/<role>/<session>``
            # -- an STS ARN without the session segment (or with a
            # third segment) is never the native session form.
            segs = _arn_resource_parts(arn, "sts", "assumed-role/")
            if (not segs or len(segs) != 2
                    or not _iam_name(segs[0])
                    or not _SESSION_NAME.fullmatch(segs[1])):
                return False
            if present("roleName") and segs[0] != raw("roleName"):
                return False
            if present("sessionName") and segs[1] != raw("sessionName"):
                return False
            if principal_session is not None \
                    and segs[1] != principal_session:
                return False
        # AWSService: generic native ARN shape already enforced.
    # Alias/linkage fields count only when they match the native
    # linked value extracted from the ARN / native fields.
    role_name = None
    session_name = None
    if kind in _ROLE_TYPES:
        if arn is not None and arn["service"] == "sts":
            segs = _arn_resource_parts(arn, "sts", "assumed-role/") or []
            if segs:
                role_name = segs[0]
            if len(segs) > 1:
                session_name = segs[1]
        if present("roleName"):
            if role_name is not None and raw("roleName") != role_name:
                return False
            role_name = raw("roleName")
        if present("sessionName"):
            if session_name is not None and raw("sessionName") != session_name:
                return False
            session_name = raw("sessionName")
        # The native principalId session must be THE session: a
        # principalId naming another session disagrees with both
        # the ARN session and the sessionName field.
        if principal_session is not None and session_name is not None \
                and principal_session != session_name:
            return False
        # ``role``/``roleArn`` are aliases, never native links: when
        # present they must name exactly the linked role.
        if present("role") and (role_name is None
                                or raw("role") != role_name):
            return False
        if present("roleArn"):
            # A roleArn is admitted ONLY cotejable against the
            # session ARN: without that ARN its partition/account
            # have nothing to cotejar against and never link.
            if arn is None:
                return False
            linked = _parse_arn(raw("roleArn"))
            segs = (_arn_resource_parts(linked, "iam", "role/")
                    if linked else None)
            if (not _iam_path(segs)
                    or role_name is None or segs[-1] != role_name
                    or (account is not None and linked["account"] != account)):
                return False
            # Partition (and account) must be the session ARN's:
            # a roleArn from another partition/account never links.
            if arn is not None and (linked["partition"] != arn["partition"]
                                    or linked["account"] != arn["account"]):
                return False
    elif present("role") or present("roleArn"):
        return False
    if kind == "WebIdentityUser":
        if (principal_session is not None and present("sessionName")
                and principal_session != raw("sessionName")):
            return False
        issuer = raw("issuer") if present("issuer") else None
        for alias in _PROVIDER_ALIASES:
            if present(alias) and (issuer is None or not _provider_matches(
                    raw(alias), issuer, arn, arn_required=alias.endswith("Arn"))):
                return False
    elif any(present(alias) for alias in _PROVIDER_ALIASES):
        return False
    return True


def _session_context_matches(identity):
    """Tie native session issuer and federation projections to the actor."""
    if "sessionContext" not in identity:
        return True
    context = identity["sessionContext"]
    if type(context) is not dict or not set(context) <= {
            "sessionIssuer", "webIdFederationData", "attributes",
            "sourceIdentity", "ec2RoleDelivery"}:
        return False
    for name in ("sourceIdentity", "ec2RoleDelivery"):
        if name in context and not _clean_token(context[name]):
            return False
    if "attributes" in context:
        attributes = context["attributes"]
        if type(attributes) is not dict or not set(attributes) <= {
                "creationDate", "mfaAuthenticated"}:
            return False
        if "creationDate" in attributes:
            exact_stamp(attributes["creationDate"])
        if "mfaAuthenticated" in attributes and attributes["mfaAuthenticated"] not in (
                "true", "false"):
            return False
    if "webIdFederationData" in context:
        web = context["webIdFederationData"]
        if (type(web) is not dict or not set(web) <= {"federatedProvider", "attributes"}
                or identity["type"] not in _ROLE_TYPES):
            return False
        if identity["type"] == "WebIdentityUser":
            if "federatedProvider" in web and not _provider_matches(
                    web["federatedProvider"], identity["issuer"], _parse_arn(identity["arn"])):
                return False
        elif "federatedProvider" in web:
            # AssumedRole via web federation still has a role identity,
            # but cannot supply unlinked issuer/subject projections.
            return False
        attributes = web.get("attributes", {})
        if (type(attributes) is not dict or not set(attributes) <= {
                "subject", "sub", "issuer", "iss", "audience", "aud"}
                or any(not _clean_token(value) for value in attributes.values())):
            return False
        for keys, expected in (
                (("subject", "sub"), identity.get("subjectFromWebIdentityToken")),
                (("issuer", "iss"), identity.get("issuer")),
                (("audience", "aud"), attributes.get("audience", attributes.get("aud")))):
            if any(key in attributes and attributes[key] != expected for key in keys):
                return False
    if "sessionIssuer" not in context:
        return True
    issuer = context["sessionIssuer"]
    if (type(issuer) is not dict
            or set(issuer) != {"type", "principalId", "arn", "accountId", "userName"}):
        return False
    actor_arn = _parse_arn(identity.get("arn"))
    issuer_arn = _parse_arn(issuer["arn"])
    if actor_arn is None or issuer_arn is None:
        return False
    if (actor_arn["partition"] != issuer_arn["partition"]
            or actor_arn["account"] != issuer_arn["account"]
            or issuer["accountId"] != actor_arn["account"]):
        return False
    if identity["type"] in _ROLE_TYPES:
        role = _arn_resource_parts(issuer_arn, "iam", "role/")
        session = _arn_resource_parts(actor_arn, "sts", "assumed-role/")
        return bool(_iam_path(role) and session
                    and issuer["type"] == "Role"
                    and issuer["principalId"] == identity["principalId"].split(":")[0]
                    and issuer["userName"] == role[-1] == session[0]
                    and identity.get("roleArn", issuer["arn"]) == issuer["arn"])
    if identity["type"] == "IAMUser":
        user = _arn_resource_parts(actor_arn, "iam", "user/")
        return bool(user and issuer["type"] == "IAMUser"
                    and issuer["principalId"] == identity.get("principalId")
                    and issuer["arn"] == identity["arn"] and issuer["userName"] == user[-1])
    return False


def _lookup_identity_matches(row, identity):
    if "AccessKeyId" in row and row["AccessKeyId"] != identity.get("accessKeyId"):
        return False
    if "Username" not in row:
        return True
    kind = identity["type"]
    arn = _parse_arn(identity.get("arn"))
    if kind in _ROLE_TYPES or kind == "FederatedUser":
        expected = identity["principalId"].split(":", 1)[1]
    elif kind == "IAMUser":
        expected = arn["resource"].rsplit("/", 1)[-1] if arn else identity.get("userName")
    elif kind == "Root":
        expected = identity.get("userName", "root")
    elif kind == "AWSService":
        expected = identity.get("invokedBy", identity["accountId"])
    else:
        expected = identity.get("accountId", identity.get("principalId"))
        if expected is None and arn is not None:
            expected = arn["account"]
    return row["Username"] == expected


def _identity_attributable(identity):
    """Sufficient NATIVE attribution for one ``userIdentity``.

    Every present identifying field must first pass its native-shape
    and cross-field checks (:func:`_identity_native_fields`). Then,
    per type -- COMPLETE forms only, never partials: Root needs
    accountId plus its root principal/ARN (the principal IS the
    account); IAMUser needs a native principalId (``AIDA`` id) or
    ARN, or accountId+userName; FederatedUser REQUIRES the native
    principalId (``<account>:<name>``) with accountId, its account
    and name cotejados DIRECTLY against every other source present
    (accountId, userName and the ARN itself -- principal and ARN
    must concord without a userName intermediary); AssumedRole
    REQUIRES BOTH the principal-with-session
    (``<roleId>:<session>`` principalId) AND the FULL session ARN
    (``assumed-role/<role>/<session>``), cotejados entre sí
    (account equality, session equality, role/session fields and
    a roleArn's partition+account against that session ARN --
    principal-only, ARN-only and fields-only forms never
    attribute); WebIdentityUser REQUIRES that same complete
    principal+session-ARN pair PLUS native provider
    (authority-validated ``issuer``) + subject + accountId
    (issuer/subject/account alone, or either session source alone,
    never attributes); AWSService REQUIRES the export form -- the
    numeric account principalId, the ARN and accountId ALL
    present and equal; AWSAccount may attribute on a native
    accountId alone (the account IS the AWSAccount principal),
    with account equality across principal/ARN whenever present.
    """
    kind = identity.get("type")
    if kind not in _IDENTITY_KNOWN_TYPES:
        return False
    if not _identity_native_fields(identity):
        return False

    def tok(field):
        return _clean_token(identity.get(field))

    def acct(field="accountId"):
        value = identity.get(field)
        return type(value) is str and bool(_ACCOUNT12.fullmatch(value))

    arn = _parse_arn(identity.get("arn")) if tok("arn") else None
    if kind == "Root":
        return acct() and (acct("principalId")
                           or (arn is not None and arn["service"] == "iam"
                               and arn["resource"] == "root"))
    if kind == "IAMUser":
        return (bool(tok("principalId") and _USER_UID.fullmatch(
                    identity["principalId"]))
                or arn is not None
                or (acct() and _iam_name(identity.get("userName"))))
    if kind == "FederatedUser":
        # REQUIRES the native principal ``<account>:<name>`` plus
        # accountId: the principal is never optional and an
        # ARN-only or account+userName-only form is partial.
        # Account/name cotejo against accountId, userName and the
        # ARN ran in the native-fields pass (ARN directly).
        return bool(acct() and tok("principalId")
                    and _FED_PRINCIPAL.fullmatch(identity["principalId"]))
    if kind in ("AssumedRole", "WebIdentityUser"):
        # COMPLETE session pair, both sources REQUIRED and
        # cotejados: the ``<roleId>:<session>`` principalId AND
        # the FULL ``assumed-role/<role>/<session>`` ARN, under a
        # 12-digit accountId equal to the ARN account (native
        # pass), with principal session == ARN session == any
        # sessionName/roleName/roleId present and a roleArn's
        # partition+account == the session ARN's. Principal-only,
        # ARN-only and fields-only proofs are partial forms.
        if not acct():
            return False
        principal_match = (_ROLE_SESSION_PRINCIPAL.fullmatch(
                               identity["principalId"])
                           if tok("principalId") else None)
        if principal_match is None or arn is None:
            return False
        segs = _arn_resource_parts(arn, "sts", "assumed-role/")
        if not segs or len(segs) != 2:
            return False
        if segs[1] != principal_match.group(2):
            return False
        if kind == "AssumedRole":
            return True
        # WebIdentityUser additionally REQUIRES the native
        # provider authority and the token subject.
        return bool(_issuer_valid(identity.get("issuer"))
                    and tok("subjectFromWebIdentityToken"))
    if kind == "AWSAccount":
        return bool(acct() or acct("principalId") or arn is not None)
    if kind == "AWSService":
        # The export form, complete: numeric account principalId,
        # ARN and accountId ALL present -- and equal (native pass
        # coteja principal==accountId==ARN account unconditionally
        # for a present principal, and ARN account==accountId).
        return bool(acct() and acct("principalId") and arn is not None)
    return False


def _event_attributable(row, *, region=None, window=None):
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
        outer_time = exact_stamp(row["EventTime"])
    except (MeterError, OverflowError, OSError, ValueError):
        return False
    source, name = row["EventSource"], row["EventName"]
    if not _clean_token(source) or not _clean_token(name):
        return False
    # Native ``ReadOnly`` is a string in the service model; a boolean
    # (or number) here is a fabricated shape, never the native page.
    if "ReadOnly" in row and row["ReadOnly"] not in ("true", "false"):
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
                    "eventTime", "eventID"} <= set(inner):
        return False
    if inner["eventSource"] != source or inner["eventName"] != name:
        return False
    if inner["eventID"] != row["EventId"] or inner.get("eventId", inner["eventID"]) != inner["eventID"]:
        return False
    if region is not None and inner.get("awsRegion") != region:
        return False
    if "awsRegion" in inner and not (
            type(inner["awsRegion"]) is str and _REGION.fullmatch(inner["awsRegion"])):
        return False
    if "recipientAccountId" in inner and not (
            type(inner["recipientAccountId"]) is str
            and _ACCOUNT12.fullmatch(inner["recipientAccountId"])):
        return False
    # The inner time must be a native STRING stamp (never a numeric
    # epoch, although the longitudinal meter accepts epochs): only
    # a string is compared as an instant against the outer time.
    if type(inner["eventTime"]) is not str:
        return False
    try:
        inner_time = exact_stamp(inner["eventTime"])
    except (MeterError, OverflowError, OSError, ValueError):
        return False
    # Interior/exterior time must be the same instant: an event whose
    # inner document disagrees with its outer ``EventTime`` cannot be
    # attributed to the consulted window.
    if inner_time != outer_time or (window is not None and not window[0] <= inner_time <= window[1]):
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
    actor_arn = _parse_arn(identity.get("arn"))
    if (region is not None and actor_arn and actor_arn["partition"] != partition_for(region)):
        return False
    if not _session_context_matches(identity) or not _lookup_identity_matches(row, identity):
        return False
    if not _clean_token(inner.get("eventVersion")) \
            and "eventVersion" in inner:
        return False
    if "resources" in inner and not _resource_list_attributable(
            inner["resources"]):
        return False
    return True


def _attribution_failure_reason(row):
    """Constant reason for an event that failed attribution.

    Identity members the meter does not admit (or admits only in a validated
    shape) get their own reason; every other failure keeps the generic one.
    """
    try:
        inner = _strict_loads(row["CloudTrailEvent"])
        reason = _identity_extension_reason(inner["userIdentity"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return "invalid-page-event-attribution"
    return reason or "invalid-page-event-attribution"


def parse_cloudtrail_page(raw, *, source=None, region=None, window=None):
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
    try:
        for row in events:
            if not _event_attributable(row, region=region, window=window):
                raise MeterError(_attribution_failure_reason(row))
    except (TypeError, OverflowError, RecursionError):
        raise MeterError("invalid-page-event-attribution") from None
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
    """Legacy offline fixtures, without the provenance required for A-12.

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
    """Compare legacy offline data without conferring formal accreditation.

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
