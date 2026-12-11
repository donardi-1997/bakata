# C1 loopback access fence (candidate)

A durable root-private transaction-bound latch precedes stopping the existing
socket, proxy service and endpoint-preparation service. All three units refuse
start when the latch exists. The closed state requires no active/pending unit
and no TCP listener on port 8080. Reopen is permitted only after the caller
validates terminal evidence and runtime, then checks the exact loopback
listener. Failed reopening reseals and stops again.

The fence deliberately does not claim to cover other host or app writers:
the actual host route inventory and absence of bypasses must be independently
verified. Existing PHP cron, queues, webhook consumers and external application
writes must be addressed separately. This PR is not installed, no entrypoint
calls it, and no production operation is authorized. Real systemd fixture
proof and package reconciliation remain mandatory.

The candidate fenced_install coordinator holds the shared operations lock from
preflight through closing, outer install, terminal archive validation and
reopening. It uses only the exact prepared descriptor, requires an existing
activation and an explicit reviewed writer-containment check, and requires
private runtime smoke. Uncertain failure intentionally stays latched. The
pre-receipt crash window and recovery/reopening path still need integration.
No live CLI, boot entrypoint or stage-2 activation changes.

The opt-in fenced_recover path accepts only an exact receipt and matching latch.
Pending releases reuse the existing cold or live executor. A cleared terminal
transaction validates its archive, pointer and canonical slot, and never
replays installation. A missing receipt remains intentionally latched for
manual reconciliation. Real boot unit ordering, writer containment, and the
combined fence/transaction crash proof are still required.

Boot handoff is now explicitly split: recover_runtime_for_boot completes
runtime recovery and terminal verification while retaining the latch, then
returns and releases the lock. reopen_after_boot requires the fixed runtime
oneshot active/exited, Result=success, ExecMainStatus=0, and no pending job;
under a fresh lock it revalidates the archive and containment before opening.
The live boot script/unit is deliberately unchanged until the host-specific
containment verifier and actual systemd dependency rehearsal are available.
