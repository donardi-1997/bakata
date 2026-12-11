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
