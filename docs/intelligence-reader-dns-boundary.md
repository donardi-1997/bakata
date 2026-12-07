# Pilot DNS boundary and persistent TCP expiry evidence — 2026-12-07

The live reader candidate uses static hosts entries for proxy.research.invalid
and the original api.dropi.co hostname with exact pinned IPv4 addresses.
Preserve original TLS hostname and certificate verification. Never disable
WordPress unsafe URL checks. Docker's embedded resolver may forward via the
daemon; loopback DNS configuration alone is not a proof of containment.

DnsBoundary supplies exact raw OUTPUT drops, before Docker's NAT OUTPUT
translation: all traffic to 127.0.0.11 plus TCP/UDP destination port 53 in
IPv4, and TCP/UDP port 53 in IPv6. The host controller must independently
verify exact namespace identities, install and inspect rules before admitting
real code or credentials, prevent NET_ADMIN/namespace changes by workloads,
and maintain the actual host egress boundary (including DoH containment).
No production namespace mutation or activation CLI is included in the module.

## Evidence

- SSM 137094f1-e466-4ee2-9ca2-bb8ebb89c8d0: exact previous kernel guard
  fc428dc tested in three isolated namespaces without an external route.
  An established synthetic TCP echo stream exchanged one byte before lease
  expiry; a second byte sent after expiry received no response while stale
  ordinary iptables allow rules remained. This demonstrates payload blockage
  after expiry, not immediate socket destruction or a provider TLS test.
  WordPress and DB IDs/start times/health unchanged.
- SSM 48bf8ddd-0cbb-4ce4-b0a5-3c41dbc1d767, exact DNS code c53b18a:
  two unit tests passed. A disposable actual internal isolated Docker bridge
  and a bounded nonroot PHP container used a separate namespace with no
  default route; raw OUTPUT rules applied only inside that namespace.
  Both the parent and a second nonroot worker sharing its namespace resolved
  exact static hosts and failed direct UDP/TCP queries to 127.0.0.11.
  Pre-NAT drop counter increased. Both containers and bridge removed;
  commercial IDs/start times/health unchanged. The public-looking address
  was a static synthetic mapping only, never contacted. No provider calls,
  credentials, commercial firewall or QA changes.

## Open gates

This proves the internal shared-worker DNS path, not yet the real dual-homed
proxy namespace, its startup sequence or actual NAT path. Validate those
separately before admitting live code. Integrate the guard and static hosts
with the exact image-bound launch, root-only durable one-shot intent,
kernel lease inspection, independent supervision and crash/late-create
reconciliation. Prevent any grant replay; keep guard drops while resources
or late creators may exist. Reader identity stays disabled until effective
local authentication and complete real-shaped synthetic rehearsals pass.


### Dual-homed production Docker rehearsal

SSM d1727abe-7e5b-4e96-9d17-d5db09f32a76 succeeded against consolidated
head 1d0389affd61beb3dd0f146731445456378982e8. A root-only durable audit
intent preceded deny-only firewall installation, subnet/route overlap
checks and creation of an internal isolated bridge plus an external
bridge with deny-only host rules. One disposable nonroot PHP container
from the approved worker image was attached to both networks; it ran only
synthetic sleep/probe code, not the live proxy. Exact namespace identity
and actual IPv4 default route were verified. Raw OUTPUT DNS drops installed
before probes. Static provider hostname resolved to the local synthetic
mapping, embedded UDP/TCP resolver queries were blocked, pre-NAT counter
increased, and TEST-NET external TCP and IMDS probes were denied. Both
bridges, container and scoped host rules removed after successful scoped
inventory; commercial container IDs/start times/health unchanged.
No token access, real supplier traffic, or QA change. This establishes
dual-network DNS containment for the fixture, not live proxy image/startup
or positive NAT egress; the operational integration gates remain open.

The three stacked PRs #245/#247/#248 are consolidated on #248 against main
586a4dea16bb3e7d121cda7c106c2e7e9bb8fe88, preserving all nine original
changed files byte-for-byte at the synchronization commit. Older PRs
remain open until consolidated CI and merge are confirmed.
