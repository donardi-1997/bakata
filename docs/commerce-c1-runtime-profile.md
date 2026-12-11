# C1 native WordPress runtime profile

This candidate extends the existing immutable runtime adapter only through
default-empty creation hooks; the existing production path stays single-network.
C1 profile checks exact old/new identity, release, transaction label, read-only
client mount, two pinned networks, IPs and host privilege restrictions. It
reuses the real PHP effective-tree digest, Apache probe and MariaDB SELECT 1,
plus a UID 33 credential readability check. Creation preserves the captured
original template and adds the reviewed mount and transaction label.

No production entrypoint or activation authority. Before use the complete
backend must verify network name-to-ID independently for stopped endpoints,
actual image ID, both journal states, policy custody, aliases, guard ordering
and operations lock. Initial stage-2 activation must pin both static endpoints. An active-C1
release refuses an original with dynamic base IP before parking. C1 uses an anonymous Linux memfd inherited only by the Docker create subprocess; no named secret file persists after process exit. The existing non-C1 adapter keeps its original private-file behavior. Do not enable the existing release
gate or deploy this candidate until a native WordPress/MariaDB rehearsal and
host package reconciliation succeed.
