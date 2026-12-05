#!/usr/bin/env python3
"""Disposable WordPress container switch/rollback contract, never live CD.

A caller supplies a trusted disposable-runtime adapter. No Docker or AWS
credentials, live targets, or CLI executor are shipped here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

SHA = re.compile(r"[0-9a-f]{64}\Z")
SCOPE = re.compile(r"bakata-cd-[a-z0-9]{6,32}\Z")


class SwitchError(RuntimeError):
    pass


@dataclass(frozen=True)
class Runtime:
    scope: str
    wordpress_id: str
    database_id: str
    wordpress_volume: str
    database_volume: str
    network: str
    image_sha256: str
    release_sha256: str
    payment_approval: int
    guard_verified: bool
    internal_network: bool
    published_ports: bool

    def validate(self, scope, release):
        if not SCOPE.fullmatch(scope) or self.scope != scope:
            raise SwitchError("invalid-disposable-scope")
        if (not all(isinstance(x, str) and SHA.fullmatch(x) for x in
                    (self.wordpress_id, self.database_id, self.image_sha256,
                     self.release_sha256, release))
                or self.wordpress_id == self.database_id
                or self.release_sha256 != release):
            raise SwitchError("runtime-identity-mismatch")
        if (self.wordpress_volume != scope + "-wpdata"
                or self.database_volume != scope + "-dbdata"
                or self.network != scope + "-net"):
            raise SwitchError("runtime-resource-scope-mismatch")
        if (type(self.payment_approval) is not int or self.payment_approval != 0
                or self.guard_verified is not True or self.internal_network is not True
                or self.published_ports is not False):
            raise SwitchError("runtime-safety-gate-failed")


class DisposableAdapter(Protocol):
    def observe(self) -> Runtime: ...
    def verify_release(self, digest: str) -> None: ...
    def recreate_wordpress(self, digest: str) -> None: ...
    def verify_synthetic_state(self) -> None: ...


def _check_after(before, after, digest):
    after.validate(before.scope, digest)
    if (after.database_id, after.database_volume, after.wordpress_volume,
            after.network, after.image_sha256) != (
            before.database_id, before.database_volume, before.wordpress_volume,
            before.network, before.image_sha256):
        raise SwitchError("persistent-runtime-identity-changed")
    if after.wordpress_id == before.wordpress_id:
        raise SwitchError("wordpress-not-recreated")


def exercise(adapter: DisposableAdapter, *, scope: str, previous: str, candidate: str):
    """Recreate WP with a new code release, rollback on injected failure, repeat.

    The disposable adapter must own resources, verify immutable trees, hold
    its own lifecycle lock, and ensure network isolation. This orchestration
    does not authenticate evidence or authorize an active-service change.
    """
    if not SCOPE.fullmatch(scope) or not SHA.fullmatch(previous) or not SHA.fullmatch(candidate):
        raise SwitchError("invalid-rehearsal-identity")
    if previous == candidate:
        raise SwitchError("identical-releases")
    adapter.verify_release(previous)
    adapter.verify_release(candidate)
    before = adapter.observe()
    before.validate(scope, previous)
    adapter.verify_synthetic_state()

    def rollback(prior, switched=None):
        # A recreation may have removed WP before failing; never require an
        # observable intermediate container. A rollback is attempted once.
        try:
            adapter.verify_release(previous)
            adapter.recreate_wordpress(previous)
            restored = adapter.observe()
            _check_after(prior, restored, previous)
            if switched is not None and restored.wordpress_id == switched.wordpress_id:
                raise SwitchError("rollback-not-recreated")
            adapter.verify_synthetic_state()
            return restored
        except Exception:
            raise SwitchError("rehearsal-failed-rollback-failed") from None

    def promote(prior):
        try:
            adapter.verify_release(candidate)
        except Exception:
            raise SwitchError("rehearsal-blocked-before-switch") from None
        after = None
        try:
            adapter.recreate_wordpress(candidate)
            after = adapter.observe()
            _check_after(prior, after, candidate)
            adapter.verify_synthetic_state()
            return after
        except Exception:
            rollback(prior, after)
            raise SwitchError("rehearsal-failed-rolled-back") from None

    switched = promote(before)
    # Inject a failure after the candidate smoke and recover the prior code.
    # Keep recovery outside promote's exception handler: never retry an
    # ambiguous or failed rollback automatically.
    restored = rollback(before, switched)
    final = promote(restored)
    return {
        "schema": "bakata-disposable-wp-switch-v1", "scope": scope,
        "previous_release_sha256": previous, "candidate_release_sha256": candidate,
        "injected_failure_rollback_verified": True,
        "successful_switch_verified": True, "persistent_state_verified": True,
        "wordpress_recreated": final.wordpress_id != restored.wordpress_id,
        "deployment_authorized": False, "active_service_rollback_proven": False,
    }
