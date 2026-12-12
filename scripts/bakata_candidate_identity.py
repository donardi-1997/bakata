"""Pinned production identities for the PROD 4GB migration.

Exactly two identities are reviewed: the origin host that produced existing
backups and the destination host that receives them. Each row is a complete
(candidate, hostname, private IPv4, managed node) tuple. Callers must never
combine fields from different rows, accept prefixes or fall back to history.
No registry file, AWS inventory or environment variable can widen this set.
"""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class CandidateIdentity:
    candidate: str
    hostname: str
    private_ipv4: str
    managed_node: str


ORIGIN = CandidateIdentity(
    "bakata-prod-2gb", "ip-172-26-0-229", "172.26.0.229", "mi-071156ed6317fad48")
DESTINATION = CandidateIdentity(
    "bakata-prod-4gb", "ip-172-26-7-217", "172.26.7.217", "mi-00a0a0f9c8820db5c")

BY_CANDIDATE = MappingProxyType({row.candidate: row for row in (ORIGIN, DESTINATION)})
BY_HOSTNAME = MappingProxyType({row.hostname: row for row in (ORIGIN, DESTINATION)})


def candidate(name):
    """Exact reviewed candidate name; no prefix, case folding or default."""
    try:
        return BY_CANDIDATE[name]
    except (KeyError, TypeError):
        raise ValueError("unreviewed-candidate-identity") from None


def host(name):
    """Exact reviewed hostname; no DNS resolution or historical fallback."""
    try:
        return BY_HOSTNAME[name]
    except (KeyError, TypeError):
        raise ValueError("unreviewed-host-identity") from None


def restore_pair(running_hostname, source_candidate):
    """Validate a disposable restore without mixing or downgrading identities.

    Same identity is an ordinary drill. An origin backup restored on the
    destination is the reviewed migration path. A destination backup restored
    on the origin is rejected: it would silently move evidence backwards.
    """
    running = host(running_hostname)
    source = candidate(source_candidate)
    if source is DESTINATION and running is ORIGIN:
        raise ValueError("restore-would-downgrade-identity")
    return source, running


def receipt_pair(source_candidate, restore_candidate, restore_hostname):
    """Cross-check an explicit restore receipt against the running host."""
    source, running = restore_pair(restore_hostname, source_candidate)
    if restore_candidate != running.candidate:
        raise ValueError("restore-receipt-identity-mismatch")
    return source, running


def legacy_restore(candidate_name):
    """v1 receipts predate host binding; only the origin host ever wrote them."""
    row = candidate(candidate_name)
    if row is not ORIGIN:
        raise ValueError("ambiguous-legacy-restore-identity")
    return row
