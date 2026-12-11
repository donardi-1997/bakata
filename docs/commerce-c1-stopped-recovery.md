# Stopped C1 pending recovery coordinator (candidate)

Normal systemd boot passed #576 run 48699273966. This block adds an opt-in
coordinator for known pending C1 transactions with stopped runtime. Under the
shared lock it checks private marker, exact outer receipt and prepared record,
archive, pointer, immutable releases and recovery plan. A reviewed backend
must validate stopped DB and selected WP identities/profile before starting.
A rollback with an active inner record starts only the DB, then uses the
existing rollback; a durable outer success starts the selected new runtime
and finalizes. Unknown inventory remains blocked.

This is not wired into the real systemd unit. Marker transaction binding,
host backend with strict stopped DB validation and startup failure cleanup,
native daemon-restart proof and host package reconciliation remain gates.
No production access, provider traffic, activation or release gate removal.

C1 installation markers now contain a bounded, durable transaction ID; empty
legacy markers and mismatched IDs cannot authorize C1 recovery. A crash before
the corresponding outer receipt is written remains intentionally latched for
operator reconciliation. Ordinary legacy installation retains its empty marker.
