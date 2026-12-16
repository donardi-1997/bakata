"""Explicit control-plane adapter for one approved recurrent reader window.

No credential discovery, transport, timer installation or activation on import.
Uses the existing store-wide coordinator lock and explicit dedicated control
clients. Reader secret access remains in research_live_credential_delivery.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import re
import uuid

from .catalog_census_coordinator import read_policy, private_root
from .research_local_autocensus import _lock
from .research_reader_identity import ACCOUNT, ROLE_ARN, arn_id, binding_digest, load_binding, validate_binding, verify_local
from .research_reader_stop_watchdog import GROUP, arm, requests, verify_schedule
from .storage import encode

# Proposed control identity, not a provisioned role or an authorization grant.
CONTROL_ROLE = "BakataIntelligenceCatalogCensusController"
STOP_ROLE = f"arn:aws:iam::{ACCOUNT}:role/bakata-prod-reader-stop-watchdog-StopRole-0ypMK9tAkkcX"


def control_identity(sts):
    identity = sts.get_caller_identity()
    if (identity.get("Account") != ACCOUNT
            or not re.fullmatch(r"arn:aws:sts::"+ACCOUNT+r":assumed-role/"+CONTROL_ROLE+
                                r"/[A-Za-z0-9+=,.@_-]{2,64}", identity.get("Arn", ""))):
        raise ValueError("Dedicated census control identity required; no operator/reader/writer fallback")


def _binding_ids(binding):
    checked = validate_binding(binding)
    return arn_id(checked["profile_arn"], "profile"), arn_id(checked["anchor_arn"], "anchor")


def reader_state(client, binding):
    """Remote scope of the captured binding: exact ARNs, single role, 900 s,
    enabled booleans, and anchor source type + DER pin vs the binding."""
    checked = validate_binding(binding)
    profile_id, anchor_id = _binding_ids(checked)
    profile = client.get_profile(profileId=profile_id)["profile"]
    anchor = client.get_trust_anchor(trustAnchorId=anchor_id)["trustAnchor"]
    source = anchor.get("source")
    source_pin = None
    if isinstance(source, dict) and source.get("sourceType") == "CERTIFICATE_BUNDLE":
        data = source.get("sourceData")
        pem = data.get("x509CertificateData") if isinstance(data, dict) else None
        if isinstance(pem, str):
            try:
                from cryptography import x509
                from cryptography.hazmat.primitives import hashes
                source_pin = x509.load_pem_x509_certificate(pem.encode()).fingerprint(hashes.SHA256()).hex()
            except Exception:
                source_pin = None
    if (profile.get("profileArn") != checked["profile_arn"]
            or anchor.get("trustAnchorArn") != checked["anchor_arn"]
            or profile.get("roleArns") != [ROLE_ARN] or profile.get("durationSeconds") != 900
            or type(profile.get("enabled")) is not bool or type(anchor.get("enabled")) is not bool
            or not isinstance(source, dict) or source.get("sourceType") != "CERTIFICATE_BUNDLE"
            or source_pin != checked["ca_sha256"]):
        raise ValueError("Dedicated reader scope drift")
    return profile["enabled"], anchor["enabled"]


def verify_active_window(*, policy_path, expected_policy_digest, roles,
                         scheduler, watchdog_run, watchdog_at, now, binding,
                         expected_ca_pin=None, expected_binding_digest=None):
    """Read-only per-page authorization check for an already activated window.

    The captured binding is mandatory: its digest/pin (when supplied) and
    the remote anchor/profile scope plus watchdog targets must still match
    the identity verified at window entry.
    """
    checked = validate_binding(binding)
    if expected_binding_digest is not None and binding_digest(checked) != expected_binding_digest:
        raise ValueError("Reader binding changed during active window")
    if expected_ca_pin is not None and str(expected_ca_pin).lower() != checked["ca_sha256"]:
        raise ValueError("Reader CA pin mismatch during active window")
    approved = read_policy(policy_path, now=int(now.timestamp()))
    if approved is None or hashlib.sha256(encode(approved).encode()).hexdigest() != expected_policy_digest:
        raise ValueError("Approved policy changed during active window")
    if reader_state(roles, checked) != (True, True):
        raise ValueError("Reader disabled or target drifted during page sequence")
    if (not isinstance(watchdog_run, str) or not re.fullmatch(r"reader-[0-9a-f]{16}", watchdog_run)
            or not isinstance(watchdog_at, str)):
        raise ValueError("Exact persisted watchdog scope required")
    at = datetime.fromisoformat(watchdog_at)
    if at.tzinfo != timezone.utc or not now < at:
        raise ValueError("Watchdog UTC timestamp expired or invalid")
    expected = requests(watchdog_run, at, STOP_ROLE, now=at-timedelta(minutes=6), binding=checked)
    inventory = schedules(scheduler)
    if len(inventory) != 2 or {s.get("Name") for s in inventory} != {p["Name"] for p in expected}:
        raise ValueError("Window watchdog inventory drift")
    for item in expected:
        observed = scheduler.get_schedule(Name=item["Name"], GroupName=GROUP)
        verify_schedule(observed, item)
    return True


def schedules(client):
    result = client.list_schedules(GroupName=GROUP, MaxResults=100)
    if result.get("NextToken") or not isinstance(result.get("Schedules"), list):
        raise ValueError("Ambiguous watchdog inventory")
    return result["Schedules"]


@contextmanager
def reader_window(*, root, policy_path, sts, roles, scheduler, close_egress,
                  clock=lambda: datetime.now(timezone.utc),
                  binding=None, expected_ca_pin=None):
    """Serialize activation, task and finally-disable under the existing lock.

    The caller must not also take this same non-reentrant file lock. Both manual
    and timer adapters must enter here using the same private store root.
    """
    with _lock(private_root(root)):
        with _reader_window(policy_path=policy_path, sts=sts, roles=roles,
                            scheduler=scheduler, close_egress=close_egress,
                            clock=clock, binding=binding,
                            expected_ca_pin=expected_ca_pin) as scope:
            yield scope


@contextmanager
def _reader_window(*, policy_path, sts, roles, scheduler, close_egress,
                  clock=lambda: datetime.now(timezone.utc),
                  reserved_until=None, expected_policy_digest=None,
                  binding=None, expected_ca_pin=None):
    """Arm -> verify -> enable -> admission callback -> close -> disable.

    No supplier request is made here. Caller must reserve its durable budget
    before entry, and use the yielded callback before each real page. A failure
    never reissues a provider call. Schedules remain on uncertain closure.
    close_egress must independently close/verify the run's existing guards and
    confirm scoped resource teardown; only literal True is accepted.
    """
    now = clock()
    approved = read_policy(policy_path, now=int(now.timestamp()))
    if approved is None:
        raise ValueError("Recurrent policy not approved")
    approved_digest = hashlib.sha256(encode(approved).encode()).hexdigest()
    # Capture the binding once at entry. Local verification (pinned chain,
    # pair, CRL, terminal journal) happens BEFORE arming/enabling, and the
    # same captured targets are used for watchdog, enable and finally-disable
    # until shutdown; a later trust-file change cannot retarget closure.
    captured = validate_binding(binding) if binding is not None else load_binding()
    # REC-2: the A3-attested AWS CRL readback is part of this same
    # pre-arming fence; a missing/mismatched receipt blocks the window.
    local = verify_local(captured, expected_ca_pin=expected_ca_pin, now=now,
                         require_crl_readback=True)
    captured_digest = binding_digest(captured)
    entry_serial = local.get("leaf_serial") if isinstance(local, dict) else None
    entry_ca = local.get("ca_sha256") if isinstance(local, dict) else None
    if entry_ca is not None and entry_ca != captured["ca_sha256"]:
        raise ValueError("Reader local identity pin mismatch")
    profile_id, anchor_id = _binding_ids(captured)
    control_identity(sts)
    if reader_state(roles, captured) != (False, False) or schedules(scheduler):
        raise ValueError("Previous reader window is not closed")
    run = "reader-"+uuid.uuid4().hex[:16]
    if expected_policy_digest is not None and approved_digest != expected_policy_digest:
        raise ValueError("Reserved policy changed")
    if reserved_until is None:
        reserved_until = min(int(now.timestamp())+270, approved["valid_until"])
    if (type(reserved_until) is not int or
            not int(now.timestamp())+30 < reserved_until <= min(int(now.timestamp())+270, approved["valid_until"])):
        raise ValueError("Reserved window deadline invalid")
    deadline = datetime.fromtimestamp(reserved_until, timezone.utc)
    at = (now+timedelta(minutes=6)).replace(second=0, microsecond=0)
    planned = requests(run, at, STOP_ROLE, now=now, binding=captured)
    # Partial arming leaves successful disable schedules in place. Never enable.
    arm(scheduler, run, at, STOP_ROLE, now=now, binding=captured)
    activated = False
    result = {"run": run, "deadline": int(deadline.timestamp()),
              "watchdog_at": at.isoformat(), "targets": 2,
              "policy_digest": approved_digest,
              "reader_generation": captured["generation"],
              "reader_ca_sha256": captured["ca_sha256"],
              "reader_binding_sha256": captured_digest,
              "reader_anchor_arn": captured["anchor_arn"],
              "reader_profile_arn": captured["profile_arn"],
              "reader_leaf_serial": entry_serial,
              "state": "watchdog-verified", "provider_calls": 0}

    def admit():
        current = clock()
        current_policy = read_policy(policy_path, now=int(current.timestamp()))
        if (current.tzinfo != timezone.utc or not now <= current < deadline
                or current_policy is None
                or hashlib.sha256(encode(current_policy).encode()).hexdigest() != approved_digest
                or reader_state(roles, captured) != (True, True)):
            raise ValueError("Reader window revoked, expired or changed")
        current_local = verify_local(captured, expected_ca_pin=expected_ca_pin,
                                     now=current, require_crl_readback=True)
        if (isinstance(current_local, dict)
                and (current_local.get("leaf_serial") != entry_serial
                     or current_local.get("ca_sha256") != captured["ca_sha256"])):
            raise ValueError("Reader window revoked, expired or changed")
        observed = schedules(scheduler)
        if {s.get("Name") for s in observed} != {p["Name"] for p in planned} or len(observed) != 2:
            raise ValueError("Window watchdog inventory drift")
        for item in planned:
            verify_schedule(scheduler.get_schedule(Name=item["Name"], GroupName=GROUP), item)
        return True

    try:
        if reader_state(roles, captured) != (False, False) or clock() >= deadline-timedelta(seconds=30):
            raise ValueError("Reader admission changed during arming")
        activated = True  # Set BEFORE the first mutation, including ambiguous SDK failures.
        roles.enable_trust_anchor(trustAnchorId=anchor_id)
        roles.enable_profile(profileId=profile_id)
        admit()
        result["state"] = "reader-window-admitted"
        yield admit, result
    finally:
        failures = []
        try:
            if close_egress() is not True:
                failures.append("egress")
        except Exception:
            failures.append("egress")
        if activated:
            # Captured-at-entry targets only: local expiry/retire divergence
            # must never prevent or retarget shutdown.
            for method, key, ident in (
                    (roles.disable_profile, "profileId", profile_id),
                    (roles.disable_trust_anchor, "trustAnchorId", anchor_id)):
                try:
                    method(**{key: ident})
                except Exception:
                    failures.append("disable")
        try:
            disabled = reader_state(roles, captured) == (False, False)
        except Exception:
            disabled = False
        # Delete only this window's exact schedules, never another controller's.
        if disabled and not failures:
            try:
                for item in planned:
                    scheduler.delete_schedule(Name=item["Name"], GroupName=GROUP)
                if any(s.get("Name") in {p["Name"] for p in planned} for s in schedules(scheduler)):
                    failures.append("watchdog-cleanup")
            except Exception:
                failures.append("watchdog-cleanup")
        result["state"] = "reader-disabled-verified" if disabled and not failures else "reader-closure-uncertain"
        if not disabled or failures:
            raise ValueError("Reader closure uncertain; retain watchdog/evidence; never retry") from None
