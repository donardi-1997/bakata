"""Closed operation catalog v1 for the pull-based Bakata Host Agent.

``observe`` profiles in ``IMPLEMENTED_OBSERVE_PROFILES`` and the
``release.stage`` operation are executable in this increment. Everything else
is a declared contract: the envelope can name it, but the runtime refuses it
with a STOP and never claims or executes it. Adding an operation requires
reviewed code, negative tests, Full CI and owner authorization with the new
scope (``sol-host-agent-design.md`` §3).
"""

OBSERVE = "observe"
RELEASE_STAGE = "release.stage"

# Fixed read-only profiles wired to existing host evidence producers.
IMPLEMENTED_OBSERVE_PROFILES = ("backup-status", "host-health", "release-state")
# Present in the Sol catalog but not wired in this increment.
DECLARED_OBSERVE_PROFILES = ("bcs", "scheduler-counts")
# Non-observe operations with a reviewed offline implementation.
IMPLEMENTED_OPERATIONS = (RELEASE_STAGE,)
# Declared contracts only; each one is a STOP until its own reviewed phase.
DECLARED_OPERATIONS = ("backup.capture", "backup.publish", "release.install")

# Exactly the Sol §3 parameter bag of release.stage: pins only, never a path,
# bucket, host, command, executable or URL. ``operation_id`` repeats the
# envelope id so the owner approval binds the exact operation twice.
RELEASE_STAGE_PARAMETERS = frozenset((
    "sha",
    "ci_run_id", "ci_run_attempt",
    "bpr_run_id", "bpr_run_attempt", "bpr_artifact_id", "bpr_artifact_digest",
    "composite_digest", "composite_version", "composite_bytes",
    "manifest_digest", "migration_policy_digest", "executor_package_digest",
    "correlation_id", "operation_id"))


def operation_known(kind):
    return kind == OBSERVE or kind in IMPLEMENTED_OPERATIONS or kind in DECLARED_OPERATIONS


def operation_supported(kind):
    """True only for operations this increment may execute."""
    return kind == OBSERVE or kind in IMPLEMENTED_OPERATIONS


def profile_known(profile):
    return profile in IMPLEMENTED_OBSERVE_PROFILES or profile in DECLARED_OBSERVE_PROFILES


def profile_supported(profile):
    """True only for observe profiles this increment may execute."""
    return profile in IMPLEMENTED_OBSERVE_PROFILES
