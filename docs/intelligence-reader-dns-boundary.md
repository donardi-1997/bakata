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
