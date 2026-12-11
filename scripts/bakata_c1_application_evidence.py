"""Admission of reviewed C1 application evidence; not a collector or activator.

Never bootstrap WordPress, execute a queue, or generate an approval here.
Static release admission and fresh live-runtime admission are distinct:
a stopped transition cannot be treated as a successful live observation.
Caller must hold the shared operations lock and independently validate the
host, transaction, runtime topology, and writer containment. This module is
not wired into production entrypoints.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path

import bakata_c1_host_containment as host
import bakata_c1_swap_journal as j
import bakata_prod_release_executor as outer
import bakata_prod_upstream as up

POLICY = Path("/etc/bakata-commerce/application-containment.json")
SCHEMA = "bakata-c1-application-containment-v1"
LIVE_SCHEMA = "bakata-c1-application-live-evidence-v1"
GUARD = "wp-content/plugins/bakata-core/src/Observability/C1SchedulerContainment.php"
FLAGS = frozenset(("enabled", "cron_disabled", "http_block_external",
                   "async_denied", "authenticated_ajax_guard", "anonymous_ajax_guard"))
MAX_AGE = dt.timedelta(seconds=120)


def validate_policy(policy, releases):
    """Require explicit review for exactly the old/new immutable release set."""
    j.require(type(policy) is dict and set(policy) == {"schema", "host", "review", "releases"}
              and policy["schema"] == SCHEMA and policy["host"] == up.HOST
              and isinstance(policy["review"], str) and bool(policy["review"].strip())
              and type(policy["releases"]) is dict, "c1-app-policy-invalid")
    names = set(releases)
    j.require(1 <= len(names) <= 2 and all(isinstance(n, str) and up.RELEASE_NAME.fullmatch(n)
              for n in names) and set(policy["releases"]) == names,
              "c1-app-release-set-mismatch")
    for name, row in policy["releases"].items():
        j.require(type(row) is dict and set(row) == {"guard_sha256", "native_proof", "writer_review"}
                  and j.is_id(row["guard_sha256"])
                  and all(isinstance(row[k], str) and bool(row[k].strip())
                          for k in ("native_proof", "writer_review")),
                  "c1-app-release-review-invalid")
    return policy


def verify_release_set(releases):
    """Read a root-private review and verify the immutable guard bytes."""
    names = tuple(releases)
    policy = validate_policy(json.loads(host.read_private(POLICY, private=True),
                                       object_pairs_hook=j.unique), names)
    for name in set(names):
        release = up.RELEASES / name
        outer.verify_release(release)
        raw = host.read_private(release / GUARD)
        j.require(hashlib.sha256(raw).hexdigest() == policy["releases"][name]["guard_sha256"],
                  "c1-app-guard-drift")
    return policy


def verify_live_evidence(evidence, *, policy, transaction, identity, release, now):
    """Validate a fresh observation, not a claim that the stopped state is safe.

    The caller supplies evidence from an independently reviewed collector;
    this function does not authenticate arbitrary mappings or inspect Docker.
    Do not use the same observation as a terminal proof for a new container.
    """
    validate_policy(policy, policy.get("releases", ()) if type(policy) is dict else ())
    j.require(j.is_id(transaction) and j.is_id(identity)
              and release in policy["releases"], "c1-app-live-binding-invalid")
    j.require(type(evidence) is dict and set(evidence) == {
        "schema", "host", "transaction", "wordpress_id", "release",
        "guard_sha256", "captured_at", "runtime_running", "flags", "in_progress"
    } and evidence["schema"] == LIVE_SCHEMA and evidence["host"] == up.HOST
        and evidence["transaction"] == transaction and evidence["wordpress_id"] == identity
        and evidence["release"] == release
        and evidence["guard_sha256"] == policy["releases"][release]["guard_sha256"],
        "c1-app-live-evidence-mismatch")
    j.require(evidence["runtime_running"] is True, "c1-app-live-runtime-required")
    try:
        captured = dt.datetime.fromisoformat(evidence["captured_at"])
        age = now - captured
    except (TypeError, ValueError, OverflowError):
        raise ValueError("c1-app-live-time-invalid") from None
    j.require(captured.utcoffset() == dt.timedelta(0) and now.utcoffset() == dt.timedelta(0)
              and dt.timedelta(0) <= age <= MAX_AGE, "c1-app-live-evidence-stale")
    flags = evidence["flags"]
    j.require(type(flags) is dict and set(flags) == FLAGS
              and all(value is True for value in flags.values()), "c1-app-effective-guards-unverified")
    j.require(type(evidence["in_progress"]) is int and evidence["in_progress"] == 0,
              "c1-app-active-actions-unverified")
    return {"state": "live-observation-admitted", "transaction": transaction,
            "wordpress_id": identity, "release": release,
            "deployment_authorized": False, "activation_authorized": False}
