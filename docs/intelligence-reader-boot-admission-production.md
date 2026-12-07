# Production boot admission — follow-up candidate, 2026-12-07

Production SSM d22f57c2-a5f2-4dca-8d3e-0f62e7d4d7bb confirmed Docker and
docker.socket enabled/active; UFW enabled/active, nftables unit disabled
and inactive, firewalld absent. No matching reload timer observed (not
proof there are no other reload paths). Guarded state exists; live-egress
state absent; live-pilot state exists. WordPress and DB healthy.

Order both scoped stop units after the installed firewall services when
present. Make the separate live-egress stop a required dependency of
Docker, and live-pilot recovery depend on that stop. Do not require the
socket itself to wait for a normal service: that can introduce a boot
ordering cycle. The socket may listen, but its daemon must not start
until both required stop units complete. Tests exercise real AF_UNIX
socket activation with mock guards and daemon, failure of each guard,
and successful ordering. The live stop condition skips absent state;
future live provisioning must persist its own exact intent before any
bridge creation and must never reuse the synthetic rehearsal scope.

Watchdog evidence: reader profile enabled 21:25:22Z (CloudTrail
32fc8585-cf0d-41a5-b9d6-e955cf6a1f21); scheduled 21:28Z; anchor disable
21:28:09Z (129b901a-1e13-4fd6-ae32-00c8620e41df), profile disable
21:28:36Z (0f58e8b3-efa0-463c-8bb6-70cde226723f). Exact watchdog role,
no API errors, reader both disabled, writer both enabled, two schedules
removed and group empty. Anchor never enabled during this trial; no
session or secret retrieved.

Shared-host hard dependencies can deny storefront startup if either
stop fails. This PR does not install or enable units, restart Docker or
reboot. CI socket tests are not real Docker or reboot evidence. Before
production installation, verify the actual candidate dependency graph
(including existing live-pilot-recovery installation), conduct a
disposable-host boot and fault rehearsal, validate later firewall reload
behavior and recovery of existing state, and review availability and
rollback. Never weaken a stop just to make the store start.
