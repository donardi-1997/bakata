# BIF-01B — guarded proxy startup

The actual live-proxy entrypoint now remains closed until the controller
publishes a root-owned, read-only, single-link, exact run/deadline marker at
/run/bakata-proxy-gate/ready. Missing marker waits at most 25 seconds and
never past the run deadline. Invalid mode, owner, link or mismatched content
fails closed; the listener is not created before admission. The marker
contains only the run ID and absolute deadline, not a secret.

The future controller must mount a new per-run directory read-only, with
root-controlled parent, empty at container creation, independently verify
the exact proxy image, mounts, namespace identity, raw OUTPUT DNS guard,
dual-network routes, host deny rules and independent watchdog, and only then
publish the marker atomically and fsync. The marker is not permission for
provider traffic; reservation admission and the independent kernel/host
egress barriers remain required. Never reuse a marker or restart the proxy.

The hosted catalog validation now tests the exact production proxy entrypoint
on two internal Docker networks with a fresh synthetic ledger and mTLS PKI:
no listener before marker publication; successful mTLS connection afterward;
CONNECT without a reservation denied and ledger remains ready. The image
is exported only after the existing complete synthetic capture and new
entrypoint test pass. No public upstream dial or provider secret.

SSM 2dcf5a2e-906c-4052-b20c-f099df8fe7ff verified source 67e415e:
six offline proxy unit tests passed, actual root-owned marker accepted,
hosted CI script parsed, commercial container identities/start times/health
unchanged. This is not the actual Docker entrypoint rehearsal result; that
new CI lane is pending. No image transfer, new runtime startup, token access
or provider request. Once exact-head CI succeeds, hand off its matching
validated manifest and image bundle; verify image identities on production.
Do not substitute the older installed synthetic proxy or promote CI evidence
as real provider approval. Systemd integration and actual late-create
reconciliation remain mandatory.
