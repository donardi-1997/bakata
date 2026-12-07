# Independent kernel deadline for live catalog pilot

Candidate only. The existing ordinary iptables deny-first contract remains
required. An additional dedicated inet nftables table, empty timed IPv4
set, forward/input/output base chains at priority -10, and bridge-specific
drops must be installed and independently inspected before creating a live
egress bridge. Unrelated traffic is not matched. The set permits only the
exact pinned provider IPv4; forward rules also match the fixed proxy and
uplink, TCP 443 and correct connection states. A later ordinary filter drop
still applies. IPv6 and host-directed traffic have no exception.

The kernel timeout must not exceed 300 seconds. The controller must compute
a fresh remaining monotonic/wall-clock bound including command latency,
record an exclusive durable claim BEFORE granting, prove the exact empty
table and rule identities, refuse any second grant or ambiguous operation,
and verify the actual expiration. The pure payload builder itself cannot
enforce durable one-shot behavior or that the supplied clock is fresh.
Explicit revocation flushes only the set, leaving drops intact. Never
remove the table while a scoped bridge or possible late creator remains.
Unknown or drifted kernel state is not approval. Independently supervise
controller, Docker and expiry; preserve all ledgers and evidence.

## Verified evidence

- SSM 34dccb53-c89d-4ade-b81b-6f101830129a, exact code a84d8ed:
  three unit tests passed. Actual TCP traffic in three isolated network
  namespaces (no Internet route): empty set denied, pinned source/destination
  TCP 443 passed, wrong source/destination/port denied. Grant process killed
  with SIGKILL and ordinary iptables ACCEPT rules deliberately retained;
  new TCP connection was denied after six-second kernel expiration.
  Explicit set flush restored denial in a separate fixture exercise.
  Public-looking addresses were assigned only inside isolated namespaces.
  No real provider TLS/traffic or secret retrieval. Store container IDs,
  start times and health unchanged.
- SSM e86a3af7-ba56-4e14-9111-59e909469123, exact code fc428dc:
  three unit tests passed, actual nftables exclusive table creation rejected
  duplicate install, grant and revoke worked in an isolated namespace.
  Both store containers healthy.

## Remaining gates

No live lease service or integration is enabled. The first test checks new
connections after expiry, not a pre-existing flowing tunnel; test that
separately. Actual production Docker forwarding/NAT and embedded DNS
containment, kernel rule/lease inspection, durable one-shot grant,
abrupt/late-create reconciliation, bounded service deployment, reader
authentication and full real-shaped synthetic rehearsal remain mandatory.
Reader trust anchor and profile must remain disabled until those gates pass.
No reuse of old synthetic claims. No QA or commercial firewall changes.


## Durable grant consumption

The new research_live_grant.consume_grant records the exact binding, deadline
and SHA-256 of the grant payload in a root-only 0600 exclusive claim, with
file and directory fsync, before returning the payload. Existing partial
records and symlinks fail closed. Persistence errors or clock changes leave
the claim consumed; never delete or recreate the run directory to retry.
This is a building block for the lifecycle controller, not independent
authorization or an executable grant. The future caller must hold the
exclusive lifecycle lock, validate authorization and clock, bound command
latency, inspect actual kernel expiry, and independently revoke on uncertainty.

SSM 7371cf58-2059-437d-9649-39efe7ad5edf, exact fc0bcb6: six unit tests passed,
including partial claim, fsync failure, time drift, symlink and replay.
Actual root-owned state write and fsync passed; second consumption denied.
No firewall command executed, no provider traffic, no token read.
WordPress and MariaDB remained healthy. Integration into a supervised
one-shot service, crash/late-create reconciliation and reader authentication
remain pending.
