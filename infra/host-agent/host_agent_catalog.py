"""Closed operation catalog v1 for the pull-based Bakata Host Agent.

Only the ``observe`` profiles in ``IMPLEMENTED_OBSERVE_PROFILES`` are
executable in this increment. Everything else is a declared contract: the
envelope can name it, but the runtime refuses it with a STOP and never claims
or executes it. Adding an operation requires reviewed code, negative tests,
Full CI and owner authorization with the new scope
(``sol-host-agent-design.md`` §3).
"""

OBSERVE = "observe"

# Fixed read-only profiles wired to existing host evidence producers.
IMPLEMENTED_OBSERVE_PROFILES = ("backup-status", "host-health", "release-state")
# Present in the Sol catalog but not wired in this increment.
DECLARED_OBSERVE_PROFILES = ("bcs", "scheduler-counts")
# Declared contracts only; each one is a STOP until its own reviewed phase.
DECLARED_OPERATIONS = ("backup.capture", "backup.publish", "release.install",
                       "release.stage")


def operation_known(kind):
    return kind == OBSERVE or kind in DECLARED_OPERATIONS


def operation_supported(kind):
    """True only for operations this increment may execute."""
    return kind == OBSERVE


def profile_known(profile):
    return profile in IMPLEMENTED_OBSERVE_PROFILES or profile in DECLARED_OBSERVE_PROFILES


def profile_supported(profile):
    """True only for observe profiles this increment may execute."""
    return profile in IMPLEMENTED_OBSERVE_PROFILES
