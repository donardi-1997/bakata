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
from .research_reader_identity import ACCOUNT, ANCHOR, PROFILE, ROLE_ARN
from .research_reader_stop_watchdog import GROUP, arm, requests, verify_schedule
from .storage import encode

# Proposed control identity, not a provisioned role or an authorization grant.
CONTROL_ROLE = "BakataIntelligenceCatalogCensusController"
STOP_ROLE = f"arn:aws:iam::{ACCOUNT}:role/bakata-prod-reader-stop-watchdog-StopRole-0ypMK9tAkkcX"
PROFILE_ID = PROFILE.rsplit("/", 1)[1]
ANCHOR_ID = ANCHOR.rsplit("/", 1)[1]


def control_identity(sts):
    identity = sts.get_caller_identity()
    if (identity.get("Account") != ACCOUNT
            or not re.fullmatch(r"arn:aws:sts::"+ACCOUNT+r":assumed-role/"+CONTROL_ROLE+
                                r"/[A-Za-z0-9+=,.@_-]{2,64}", identity.get("Arn", ""))):
        raise ValueError("Dedicated census control identity required; no operator/reader/writer fallback")


def reader_state(client):
    profile = client.get_profile(profileId=PROFILE_ID)["profile"]
    anchor = client.get_trust_anchor(trustAnchorId=ANCHOR_ID)["trustAnchor"]
    if (profile.get("profileArn") != PROFILE or anchor.get("trustAnchorArn") != ANCHOR
            or profile.get("roleArns") != [ROLE_ARN] or profile.get("durationSeconds") != 900
            or type(profile.get("enabled")) is not bool or type(anchor.get("enabled")) is not bool):
        raise ValueError("Dedicated reader scope drift")
    return profile["enabled"], anchor["enabled"]


def verify_active_window(*, policy_path, expected_policy_digest, roles,
                         scheduler, watchdog_run, watchdog_at, now):
    """Read-only per-page authorization check for an already activated window."""
    approved = read_policy(policy_path, now=int(now.timestamp()))
    if approved is None or hashlib.sha256(encode(approved).encode()).hexdigest() != expected_policy_digest:
        raise ValueError("Approved policy changed during active window")
    if reader_state(roles) != (True, True):
        raise ValueError("Reader disabled or target drifted during page sequence")
    if (not isinstance(watchdog_run, str) or not re.fullmatch(r"reader-[0-9a-f]{16}", watchdog_run)
            or not isinstance(watchdog_at, str)):
        raise ValueError("Exact persisted watchdog scope required")
    at = datetime.fromisoformat(watchdog_at)
    if at.tzinfo != timezone.utc or not now < at:
        raise ValueError("Watchdog UTC timestamp expired or invalid")
    expected = requests(watchdog_run, at, STOP_ROLE, now=at-timedelta(minutes=6))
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
                  clock=lambda: datetime.now(timezone.utc)):
    """Serialize activation, task and finally-disable under the existing lock.

    The caller must not also take this same non-reentrant file lock. Both manual
    and timer adapters must enter here using the same private store root.
    """
    with _lock(private_root(root)):
        with _reader_window(policy_path=policy_path, sts=sts, roles=roles,
                            scheduler=scheduler, close_egress=close_egress,
                            clock=clock) as scope:
            yield scope


@contextmanager
def _reader_window(*, policy_path, sts, roles, scheduler, close_egress,
                  clock=lambda: datetime.now(timezone.utc),
                  reserved_until=None, expected_policy_digest=None):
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
    control_identity(sts)
    if reader_state(roles) != (False, False) or schedules(scheduler):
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
    planned = requests(run, at, STOP_ROLE, now=now)
    # Partial arming leaves successful disable schedules in place. Never enable.
    arm(scheduler, run, at, STOP_ROLE, now=now)
    activated = False
    result = {"run": run, "deadline": int(deadline.timestamp()),
              "watchdog_at": at.isoformat(), "targets": 2,
              "policy_digest": approved_digest,
              "state": "watchdog-verified", "provider_calls": 0}

    def admit():
        current = clock()
        current_policy = read_policy(policy_path, now=int(current.timestamp()))
        if (current.tzinfo != timezone.utc or not now <= current < deadline
                or current_policy is None
                or hashlib.sha256(encode(current_policy).encode()).hexdigest() != approved_digest
                or reader_state(roles) != (True, True)):
            raise ValueError("Reader window revoked, expired or changed")
        observed = schedules(scheduler)
        if {s.get("Name") for s in observed} != {p["Name"] for p in planned} or len(observed) != 2:
            raise ValueError("Window watchdog inventory drift")
        for item in planned:
            verify_schedule(scheduler.get_schedule(Name=item["Name"], GroupName=GROUP), item)
        return True

    try:
        if reader_state(roles) != (False, False) or clock() >= deadline-timedelta(seconds=30):
            raise ValueError("Reader admission changed during arming")
        activated = True  # Set BEFORE the first mutation, including ambiguous SDK failures.
        roles.enable_trust_anchor(trustAnchorId=ANCHOR_ID)
        roles.enable_profile(profileId=PROFILE_ID)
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
            for method, key, ident in (
                    (roles.disable_profile, "profileId", PROFILE_ID),
                    (roles.disable_trust_anchor, "trustAnchorId", ANCHOR_ID)):
                try:
                    method(**{key: ident})
                except Exception:
                    failures.append("disable")
        try:
            disabled = reader_state(roles) == (False, False)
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
