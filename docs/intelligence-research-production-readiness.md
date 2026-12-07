# Production reader preparation — 2026-12-06

## Verified changes
- Production Lightsail instance currently named bakata-dev-2gb, us-east-1.
- Snapshot bakata-prod-pre-reader-20261206 requested; verify available before installing anything.
- Public SSH restricted to the existing administrative /32 and Lightsail Connect. HTTP/HTTPS unchanged. SSM access verified after the change.
- Temporary two-bridge isolated network probe passed on the actual production Docker daemon (SSM command 16aa748a-edef-428f-a46d-5594603b9246). No IPv4 default route, usable IPv6 default route, metadata or host TCP connectivity, or cross-bridge TCP connection. No supplier traffic. Temporary container and networks removed; subsequent inventory confirmed absence. This was a minimal probe, not a live-proxy approval.
- Production WordPress and MariaDB healthy, Nginx active; local WordPress endpoint responded 301 as before. QA unchanged.

## Resource envelope
Production measured roughly 1095 MiB available RAM (1905 MiB total); 49 GB disk free.
Existing maximum 1728 MiB plus 256 MiB reserved for the storefront cannot fit.
The standard service now refuses insufficient available memory before claiming a run.
The hosted compact synthetic profile proposes 384 MiB database, 320 MiB worker,
64 MiB proxy, no additional container swap, and 256 MiB host reserve (1024 MiB
available required). The compact profile is NOT live approval. The complete
three-page synthetic rehearsal must pass at these exact caps. No production
runtime limits or store container settings changed. Actual production pressure
and availability must be rechecked before a bounded synthetic rehearsal.

## Remaining blockers
- Snapshot must be available; a snapshot alone does not prove application-level restore.
- Compact candidate must pass CI and be integrated into a reviewed production
  provisioning path; the existing one-shot service still uses standard limits.
- Build/pin exact worker and proxy images; verify actual host firewall for the
  live egress path, bounded watchdog and systemd lifecycle; no service install yet.
- No approved real credential in Secrets Manager under bakata/ in us-east-1.
  Provision via an authorized secure channel, never in Git, chat, or SSM command text.
- Full production synthetic rehearsal before any real provider request.


## Compact profile evidence and installable synthetic service

Snapshot `bakata-prod-pre-reader-20261206` confirmed available (60 GB).
PR #219 merged at `ec429b51b00d0827b73d2d7a61597317965cd73c`.
Hosted run 47683417041: all eleven jobs succeeded; actual ProductsModel
capture at 384/320/64 MiB, no extra swap, 23 archived observations and
offsets 0/10/20. No supplier requests. Foundation and credential checks
also succeeded at the same PR head.

Production re-inspection: 1087 MiB available, 49 GB disk free, no
pilot installation or candidate images, Python 3.12 and OpenSSL 3 present,
store containers healthy. This snapshot of headroom is not a guarantee.

This follow-up adapts the existing one-shot synthetic service, not the
live launcher, to the tested compact profile. New staged networks use
internal, IPv6-disabled, isolated IPv4 gateway mode, as verified on the
production daemon by the earlier minimal probe. DB and proxy have exact
hard memory and no extra swap limits, IPC private and loopback DNS.
Database tuning matches the approved compact capture lab. New staged
creation and pre-start checks validate these settings; existing identity
checks for cleanup remain compatible with earlier staged evidence.
Recheck available memory before claiming, starting DB and starting either
bootstrap or doctor worker. Insufficient memory before claim preserves
the one-shot opportunity. The proxy stays stopped. No capture or token.

Required next: exact-head CI real Docker staged rehearsal, reviewed
installation of pinned artifacts and service units, independent health
and capacity checks, manual synthetic one-shot and cleanup verification.
The full live egress path and live profile remain separate NO-GO gates.


## Commit-bound tested image handoff (follow-up)

The previous hosted CI destroyed the tested worker/proxy images. Do not
rebuild on the 2 GiB storefront. The new candidate export runs after the
successful synthetic capture and exact 0/10/20 checks, before CI cleanup.
It stores the exact immutable worker/proxy image IDs in one compressed
Docker archive, plus a git archive of committed service code and units.
The MariaDB reference and its exact local image ID are recorded; the
existing pinned database image can be reused only if its ID matches.

Download the two artifacts of the SAME successful workflow run and attempt:
`bakata-reader-synthetic-candidate` (bytes and manifest) and
`bakata-reader-synthetic-validated-manifest` (aggregate success gate).
Require the whole workflow completed successfully, verify MANIFEST.sha256,
byte-identical manifests, source head/base/checkout binding and both file
sizes/hashes with the reviewed verifier. No manual rebuilding or mutable
tag trust. Artifacts expire after seven days; no live permission is
conveyed by an artifact. Production transfer, safe extraction, root-owned
installation, Docker load inspection, service verification and health checks
remain a separate step. No provider token is in this package.


### First verified handoff and main-base check

PR #220 merged into main at `35241645835aae48dd8edeb469d9aa98bdbd2834`.
Its synchronized head `49534a8d5f7938c7a1baa951702d49e861cd0ed7`
and that merge have identical file contents. PR #221's first export
run [47710048140](https://github.com/donardi-1997/bakata/actions/runs/47710048140)
passed all eleven catalog validation jobs. Candidate artifact 16013345843
(181242548 bytes) and aggregate manifest artifact 16012679814 were
published and verified in CI. The artifacts expire December 13, 2026.
These are historical synthetic evidence, not permission to deploy.

The protected main branch requires Foundation `checks` for #221.
Retargeted to main; rerun applicable CI with this evidence update.
Do not disable branch protection. Use only the final approved candidate
and its matching aggregate receipt for the production installation.


### Production handoff preflight (2026-12-06)

PR #221 merged at f5d7b5c14a83538a13914e362eb10c08e968b76b.
Final catalog run 47711046596 produced candidate ZIP 16013801065 and
validated manifest ZIP 16013422504. Verified receipt ZIP digest
b5110a8a449a90119b515476beacb9345fbcf44692e1d1a108561f61b2.
The v1 archive omits the database image. Its tested image ID is
sha256:220034e0337412b731ee8f9835931f360f39375670a001f2b801d4a9e140624d,
whereas the production Docker daemon reports a different ID for the
pinned database reference. The exact tested database ID is absent.
Both host and candidate use the intended amd64 platform/reference, but
the reason for the ID discrepancy is not established. Do not substitute
the local database or modify the storefront's database image.

Bundle v2 exports all three exact tested images. Its verifier checks
Docker archive configuration hashes, the exact image set and absence
of repository tags in addition to the existing archive SHA-256 and CI
binding. The old v1 candidate is superseded for installation.

Post-merge Foundation 47711770932 failed in browser_admin at
qa/intelligence-admin.mjs:194 (0 instead of 1 observed catalog card
immediately after navigation). The fix waits for the target URL and
visible page content and applies the same synchronization to related
catalog/funnel/inbox transitions. Assertions remain in place.

Production available RAM 1145 MiB and 49 GB free; storefront DB and WP
healthy. No new deployment, Docker load, unit installation, provider
requests, AWS role changes or QA mutation. Require corrected CI,
complete v2 archive and matching validated receipt before transfer.
The AWS connector provides scoped presigned S3 upload/download support
for a private handoff; no persistent GitHub token on the server is
needed. A reviewed root-owned installer and private transfer remain
required.


## 2026-12-07 — credential saved, live admission candidate (not activated)

Administrator successfully saved the Intelligence Dropi credential in Secrets
Manager. Read-only DescribeSecret confirmed exactly one AWSCURRENT version,
store name bakata.store and local reader store ID 1. Never read the token from
an administrative console or return it to the operator. The deployed writer
remains write-only. The production instance has 1145 MiB available RAM, 46 GiB
free disk and all three previously approved OCI image IDs, with the commercial
containers healthy. This is a point-in-time measurement, not a guarantee.

The compact launcher now takes an explicit reviewed profile (default STANDARD),
passes it through capacity admission, creation and inspection, checks hard
DB/proxy memory and swap caps, private IPC and loopback DNS before counting
those roles as active, and checks the compact DB tuning and private network.
The standard profile remains 1984 MiB; compact is 1024 MiB including host reserve.
This does not approve compact live use or provision a runtime.

The CloudFormation candidate `infra/research-worker/reader-identity.template.json`
creates an independent reader-only CA trust anchor, role, and profile, disabled
by default. No writer trust/profile change. It requires the exact secret ARN,
exact AWSCURRENT VersionId and only the public PEM of a separate dedicated CA.
The role and session policy both allow only GetSecretValue with exact ARN,
VersionId and AWSCURRENT conditions. The CA must be different from the writer's
CA; use a root-controlled signing procedure and never export private keys or
mount reader AWS credentials in WordPress, the DB, proxy or page worker.
AWS ValidateTemplate passed; actual stack creation and policy/runtime tests
remain pending. Do not enable the profile merely because syntax validation
passed. Rotation of the saved secret invalidates the old pilot binding.

Remaining NO-GO gates: review and approve the compact live configuration,
provision and test the distinct reader identity, verify host egress (only
numeric approved public provider IPv4 TCP 443 from proxy; all other traffic,
metadata and host/other networks blocked; DNS containment and IPv6 verified),
implement versioned one-shot provisioning and independent recovery with
late-create protection, rehearse the complete real-shaped runtime synthetically
on production under exact memory caps, then bind explicit authorization to one
run (max 3 pages of 10, offsets 0/10/20, no retry or schedule, no commerce writes).
Do not reuse synthetic state/claim or mark a synthetic image receipt as live
approval. Keep the WordPress test button disabled until all these gates pass.


## Pinned live proxy and host firewall contract

The live proxy now requires a single canonical public IPv4 supplied by the
trusted provisioner in BAKATA_LIVE_PROVIDER_IPV4. It never resolves the upstream
at runtime and never falls back to another destination. The worker must still
verify the original provider hostname and TLS certificate; the IP alone is not
authentication. A new DNS answer requires a new reviewed pilot, not a retry.

research_live_egress.EgressBinding defines the exact deny-first policy for a
dedicated bridge, proxy address, uplink and pinned public IPv4. Default rules
deny both directions and host INPUT in IPv4 and IPv6. Explicit provider
admission permits only proxy source /32 to provider destination /32 TCP 443
via the reviewed uplink and established return traffic; IPv6 and host access
remain denied. The private bridge must remain internal and isolated; no
cross-network attachment by unrelated containers is allowed. Use exact
per-run labels and immutable evidence. Rule-prefix verification is a pure
contract on normalized tokens, not a kernel inspection or an authorization.

Before using the contract, implement a trusted host adapter that installs
deny-only rules before bridge creation; verifies the active iptables/nftables
backend, FORWARD chain ordering, route, subnet non-overlap, exact bridge and
proxy membership, no Docker embedded-DNS forwarding, no alternative routes
or host access; and admits the narrow TCP exception only after independent
recovery/watchdog is active. Use explicit hostname mapping if PHP's safe
URL validation requires resolution. Never disable reject_unsafe_urls or TLS
verification. Independently verify the actual normalized rule semantics,
including NAT behavior and existing conntrack state. Prove failure closes
egress even if the creator is killed; retain the deny rules when cleanup is
uncertain. Remove only owned rules after confirmed scoped teardown.
No broad ACCEPT, no direct provider connectivity from the page worker,
no changes to the storefront bridge or global firewall defaults.

All new tests use synthetic addresses and do not open sockets to the provider.
The older installed image set is synthetic evidence; the updated live proxy
must be built, tested and handed off as an exact immutable candidate. No real
provider request, credential read, firewall mutation or live enablement has
been performed in this change.


## Deny-only host adapter rehearsal (2026-12-07)

The internal DenyAdapter accepts only a validated per-run EgressBinding and
root controller. It requires nf_tables and DOCKER-USER as first FORWARD rule
for IPv4 and IPv6, bridge absence and no existing scoped rules. It installs
only exact top-of-chain DROP rules, verifies their order and uniqueness, and
leaves partial rules in place after uncertain mutations. Removal rejects an
existing interface, unexpected owned rule or duplicate and removes only exact
owned drops. The caller must maintain durable intent, lifecycle lock and
independently prove creator quiescence; this adapter alone cannot exclude late
Docker creates. No live allow operation or CLI is included.

Production SSM 2ca7b196-e54f-4785-9969-306c401b34ff verified exact source
12d6f4d82a6ac9730a3b45834176a2bcdca8a76a (not installed in active runtime).
Ten offline tests passed. A disposable Linux network namespace, checked to
differ from PID 1's namespace, used actual iptables/ip6tables nf_tables with
a synthetic DOCKER-USER chain. Install, prefix verification, refusal to remove
with a dummy interface present, then exact cleanup and baseline restoration
passed. Both commercial container IDs, start times and healthy status were
unchanged. No provider requests, credentials, active host firewall changes,
or QA mutations. The namespace exercise does not verify production's actual
Docker forwarding/NAT/DNS path or permit real egress.

Next: integrate durable intent and ownership proof before bridge creation;
run a deny-only actual Docker bridge rehearsal under the production rules
with independently verified teardown. Keep all allow transitions and real
provider calls blocked until route/DNS isolation, independent watchdog,
updated immutable proxy handoff and reader identity are approved.


### Actual production Docker deny-bridge rehearsal — 2026-12-07

PR #241 and stacked #243 synchronized with main b900732cc631e569c915cff3b6804ea8bf5b76d1 without overlapping files. SSM f16c58eb-1b53-4059-9151-a0ee5da2e755 succeeded against the exact adapter source in 05e61817d3b0704da50e04a75e06a89b5d10a3bf.

The first preflight stopped before mutation because the candidate directory was root:root 0755; verified no intent, bridge, container or scoped rules had been created, then corrected it to 0700 inside the already private root-owned parent. The successful rehearsal verified the pinned source, available memory, non-overlapping host routes/Docker subnets and healthy commercial containers. A root-only durable intent was recorded before inserting the deny-only IPv4/IPv6 rules. Created one dedicated external bridge and one bounded nonroot PHP container from the previously approved immutable worker image. With an IPv4 default route present, TCP probes to IMDS, the host, bridge gateway and TEST-NET external address 192.0.2.1:443 were denied. No external IPv6 default route; both IPv4 INPUT and DOCKER-USER drop counters increased. Container exited zero. Exact owned container and network were removed, their absence verified, then only the owned deny rules were removed. Commercial IDs, start times and health were unchanged. The root-only audit evidence is retained.

No supplier call, token read, real allow rule or QA change. This proves deny-only behavior of the actual production Docker path for those probes, not DNS containment, IPv6 packet filtering under a usable route, positive provider egress, or crash/late-create recovery. Those gates remain open. Existing live-reader activation remains NO-GO.
