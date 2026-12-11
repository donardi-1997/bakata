"""Two-phase C1 boot recovery contract; not installed as a boot entrypoint.

Runtime recovery never starts the dependent upstream socket. A separate
post-boot invocation checks systemd readiness and revalidates durable evidence
under the same lock. No temporary authorization token crosses the boundary.
The reviewed caller must implement real host and writer containment checks.
"""
import contextlib

from bakata_c1_access_fence import AccessFence
from bakata_c1_fenced_release import fenced_recover
from bakata_c1_descriptor import require_boot_clear
import bakata_c1_swap_journal as j

RUNTIME_UNIT = "bakata-prod-runtime.service"


def recover_runtime_for_boot(*, ledger, backend, marker, activation, lock_factory,
                             verify_containment, smoke, fence_factory=AccessFence, verify_live=None):
    """Run from the runtime boot phase, with socket still durably fenced."""
    with lock_factory():
        result = fenced_recover(
            ledger=ledger, backend=backend, marker=marker, activation=activation,
            lock_factory=contextlib.nullcontext, verify_containment=verify_containment,
            smoke=smoke, cold=True, fence_factory=fence_factory, defer_reopen=True,
            verify_live=verify_live)
        j.require(result["state"] in ("succeeded", "rolled-back")
                  and result["access"] == "closed", "c1-boot-recovery-not-closed")
        require_boot_clear(ledger=ledger, outer_path=backend.outer_path, marker=marker,
                           policy_present=True, current=backend.current.resolve(strict=True))
        return result


def require_runtime_unit_ready(fence):
    # Require the actual fixed oneshot, not merely a running container.
    for prop, expected in (("ActiveState", "active"), ("SubState", "exited"),
                           ("Result", "success"), ("ExecMainStatus", "0")):
        observed = fence.command("/usr/bin/systemctl","show","--property="+prop,
                                 "--value",RUNTIME_UNIT)
        j.require(observed == expected, "c1-boot-runtime-unit-not-ready")
    job = fence.command("/usr/bin/systemctl","show","--property=Job","--value",RUNTIME_UNIT)
    j.require(job in ("","0"), "c1-boot-runtime-unit-job-pending")


def reopen_after_boot(*, ledger, backend, marker, activation, lock_factory,
                      verify_containment, smoke, fence_factory=AccessFence, verify_live=None):
    """Separate invocation only after runtime systemd start has completed."""
    with lock_factory():
        fence = fence_factory(ledger)
        require_runtime_unit_ready(fence)
        # This phase may not reconcile an unfinished transaction or start WP.
        require_boot_clear(ledger=ledger, outer_path=backend.outer_path, marker=marker,
                           policy_present=True, current=backend.current.resolve(strict=True))
        def guarded_containment():
            require_runtime_unit_ready(fence)
            verify_containment()
        return fenced_recover(
            ledger=ledger, backend=backend, marker=marker, activation=activation,
            lock_factory=contextlib.nullcontext, verify_containment=guarded_containment,
            smoke=smoke, cold=False, fence_factory=lambda ledger:fence,
            verify_live=verify_live)
